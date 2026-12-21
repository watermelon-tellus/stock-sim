/**
 * 持倉行情牆：Cloudflare Worker 版行情代理（與 stock-proxy.py 的 /api/* 相同）
 *
 * 只轉送到 twse.com.tw / tpex.org.tw 的固定 API，參數全部白名單驗證。
 *
 * 環境變數（Cloudflare 後台 → Worker → Settings → Variables and Secrets）
 *   ALLOWED_ORIGINS  允許的網頁來源，逗號分隔，例如
 *                    https://你的帳號.github.io,http://127.0.0.1:8765
 *   ACCESS_KEY       （Secret）存取金鑰；網頁在「設定 → 行情代理」填同一組
 *
 * API
 *   GET /api/quote?codes=0050,2330
 *   GET /api/close?code=0050&date=20261209
 *   GET /api/closes?date=20261201&codes=2412,0050
 *   GET /api/dividends?from=20260101&to=20261231&codes=0056,00878   （最長 20 個月）
 *   GET /api/health
 */

const CODE_RE = /^[0-9A-Z]{4,6}$/;
const DATE_RE = /^\d{8}$/;
const UA = "Mozilla/5.0 (personal portfolio simulator)";
const MIN_GAP = 1500;          // 證交所歷史資料對連續請求會暫時封鎖，間隔 1.5 秒
const MAX_DIV_MONTHS = 20;     // 免費方案每次請求最多 50 個子請求

/* ---------- isolate 內快取與節流（Worker 重啟即清空，足夠個人使用） ---------- */
const memo = new Map();
async function cached(key, ttlMs, fn) {
  const hit = memo.get(key);
  if (hit && Date.now() - hit.t < ttlMs) return hit.v;
  const v = await fn();
  memo.set(key, { t: Date.now(), v });
  if (memo.size > 300) for (const k of [...memo.keys()].slice(0, 150)) memo.delete(k);
  return v;
}
let lastHit = 0, chain = Promise.resolve();
function throttle() {
  const p = chain.then(async () => {
    const wait = MIN_GAP - (Date.now() - lastHit);
    if (wait > 0) await new Promise((r) => setTimeout(r, wait));
    lastHit = Date.now();
  });
  chain = p.catch(() => {});
  return p;
}
class Upstream extends Error {}
async function fetchJson(url, retry = true) {
  if (!url.includes("mis.twse")) await throttle();
  const host = new URL(url).host;
  let res;
  try {
    res = await fetch(url, { headers: { "User-Agent": UA, Accept: "application/json" }, signal: AbortSignal.timeout(12000) });
  } catch (e) { throw new Upstream(`${host} 連線失敗：${e.name || "Error"}`); }
  const text = await res.text();
  const snippet = () => text.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim().slice(0, 60);
  if (!res.ok) throw new Upstream(`${host} 回應 HTTP ${res.status}：${snippet()}`);
  try { return JSON.parse(text); } catch {
    if (retry) { await new Promise((r) => setTimeout(r, 800)); return fetchJson(url, false); }   // 瞬間限流時重試一次
    throw new Upstream(`${host} 回應不是 JSON（HTTP ${res.status}，可能封鎖雲端 IP）：${snippet()}`); }
}

/* ---------- 工具 ---------- */
const num = (t) => { const v = parseFloat(String(t ?? "").replace(/,/g, "")); return isFinite(v) && v > 0 ? v : null; };
const firstLevel = (s) => num(String(s || "").split("_")[0]);
const qs = (o) => new URLSearchParams(o).toString();
const iso = (d) => d.toISOString().slice(0, 10);
const ymd = (d) => iso(d).replaceAll("-", "");
const parseYmd = (s) => new Date(Date.UTC(+s.slice(0, 4), +s.slice(4, 6) - 1, +s.slice(6, 8)));
function taipeiToday() { return new Date(Date.now() + 8 * 3600e3); }   // 只取年月日
function rocToIso(t) {
  const m = String(t).match(/^\s*(\d{2,3})\D+(\d{1,2})\D+(\d{1,2})/);
  return m ? `${+m[1] + 1911}-${m[2].padStart(2, "0")}-${m[3].padStart(2, "0")}` : null;
}
function parseCodes(s, max) {
  const set = [...new Set(String(s || "").split(",").map((c) => c.trim().toUpperCase()).filter(Boolean))].sort();
  return set.length && set.length <= max && set.every((c) => CODE_RE.test(c)) ? set : null;
}

/* ---------- 即時報價 ---------- */
const INDEX = { TAIEX: ["tse", "t00", "加權指數"], TPEX: ["otc", "o00", "櫃買指數"] };   // 大盤指數在 MIS 的頻道
const INDEX_BY_CH = { t00: "TAIEX", o00: "TPEX" };
async function quote(codes) {
  const ch = codes.flatMap((c) => INDEX[c] ? [`${INDEX[c][0]}_${INDEX[c][1]}.tw`] : [`tse_${c}.tw`, `otc_${c}.tw`]).join("|");
  const data = await fetchJson("https://mis.twse.com.tw/stock/api/getStockInfo.jsp?" + qs({ ex_ch: ch, json: "1", delay: "0", _: Date.now() }));
  const out = [];
  for (const m of data?.msgArray || []) {
    const code = INDEX_BY_CH[m.c] || String(m.c || "").toUpperCase();
    if (!CODE_RE.test(code)) continue;
    const last = num(m.z), bid = firstLevel(m.b), ask = firstLevel(m.a), prev = num(m.y);
    let price = last, basis = "trade";
    if (price == null && bid && ask) { price = Math.round((bid + ask) / 2 * 100) / 100; basis = "mid"; }
    else if (price == null && (bid || ask)) { price = bid || ask; basis = "bidask"; }
    else if (price == null) { price = prev; basis = "prevclose"; }
    const ix = INDEX[code];
    out.push({ code, name: ix ? ix[2] : m.n || "", market: ix ? "指數" : m.ex === "tse" ? "上市" : "上櫃", price, basis, prevClose: prev,
      volume: ix ? null : num(m.v),
      open: num(m.o), high: num(m.h), low: num(m.l), date: m.d || "", time: m.t || "" });
  }
  return out;
}

/* ---------- 單檔某日收盤 ---------- */
async function closeOn(code, date) {
  const y = date.slice(0, 4), mo = date.slice(4, 6), d = date.slice(6);
  const roc = `${+y - 1911}/${mo}/${d}`;
  const pick = (rows) => { let best = null; for (const r of rows || []) if (r[0] <= roc && num(r[6])) best = r; return best; };
  const twse = await fetchJson("https://www.twse.com.tw/exchangeReport/STOCK_DAY?" + qs({ response: "json", date, stockNo: code }));
  if (twse?.stat === "OK") { const r = pick(twse.data); if (r) return { code, date: r[0], close: num(r[6]), market: "上市" }; }
  const tpex = await fetchJson("https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock?" + qs({ code, date: `${y}/${mo}/${d}`, response: "json" }));
  const r = pick(tpex?.tables?.[0]?.data);
  return r ? { code, date: r[0], close: num(r[6]), market: "上櫃" } : null;
}

/* ---------- 某日多檔收盤（休市順延）：只留下請求的代號，節省記憶體 ---------- */
async function marketCloses(date, want) {
  const out = {};
  const twse = await fetchJson("https://www.twse.com.tw/exchangeReport/MI_INDEX?" + qs({ response: "json", date, type: "ALLBUT0999" }));
  let traded = false;
  for (const t of twse?.tables || []) {
    const f = t.fields || [];
    const ci = f.indexOf("證券代號"), pi = f.indexOf("收盤價");
    if (ci < 0 || pi < 0) continue;
    for (const r of t.data || []) {
      traded = true;
      const c = String(r[ci]).trim();
      if (want.has(c)) { const v = num(r[pi]); if (v) out[c] = v; }
    }
    break;
  }
  if (!traded) return null;                       // 上市休市即全市場休市
  if ([...want].some((c) => !(c in out))) {       // 全部在上市找到就不必抓上櫃
    const tp = await fetchJson("https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?" + qs({ date: `${date.slice(0, 4)}/${date.slice(4, 6)}/${date.slice(6)}`, response: "json" }));
    for (const r of tp?.tables?.[0]?.data || []) {
      const c = String(r[0]).trim();
      if (want.has(c) && !(c in out)) { const v = num(r[2]); if (v) out[c] = v; }
    }
  }
  return out;
}
async function closesFrom(date, codes) {
  const want = new Set(codes);
  const today = taipeiToday();
  let day = parseYmd(date);
  for (let i = 0; i < 11; i++, day = new Date(day.getTime() + 86400e3)) {
    if (day > new Date(today.getTime() + 86400e3)) return null;
    if ([0, 6].includes(day.getUTCDay())) continue;
    const key = ymd(day);
    const recent = today - day < 2 * 86400e3;
    const px = await cached(`m:${key}:${codes.join(",")}`, recent ? 600e3 : 7 * 86400e3, () => marketCloses(key, want));
    if (px) return { date: iso(day), closes: Object.fromEntries(codes.map((c) => [c, px[c] ?? null])) };
  }
  return null;
}

/* ---------- 除權息 ---------- */
function* monthWindows(a, b) {
  let y = +a.slice(0, 4), m = +a.slice(4, 6);
  const ey = +b.slice(0, 4), em = +b.slice(4, 6);
  while (y < ey || (y === ey && m <= em)) {
    const first = new Date(Date.UTC(y, m - 1, 1)), last = new Date(Date.UTC(y, m, 0));
    yield [ymd(first), ymd(last)];
    if (m === 12) { y++; m = 1; } else m++;
  }
}
async function dividendMonth(first, last) {
  const out = [];
  const twse = await fetchJson("https://www.twse.com.tw/exchangeReport/TWT49U?" + qs({ response: "json", startDate: first, endDate: last }));
  if (twse?.stat === "OK") {
    const f = twse.fields || [];
    const ci = f.indexOf("股票代號"), di = f.indexOf("資料日期"), vi = f.indexOf("權值+息值"), ti = f.indexOf("權/息");
    for (const r of twse.data || []) {
      const code = String(r[ci]).trim(), kind = String(r[ti]).trim(), v = num(r[vi]);
      if (CODE_RE.test(code) && v) out.push({ code, date: rocToIso(r[di]), cash: kind === "息" ? v : null, total: v, kind, status: "done", market: "上市" });
    }
  }
  const tp = await fetchJson("https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ?" + qs({
    startDate: `${first.slice(0, 4)}/${first.slice(4, 6)}/${first.slice(6)}`, endDate: `${last.slice(0, 4)}/${last.slice(4, 6)}/${last.slice(6)}`, response: "json" }));
  const t = tp?.tables?.[0];
  if (t) {
    const f = t.fields || [];
    const ci = f.indexOf("代號"), di = f.indexOf("除權息日期"), ki = f.indexOf("權/息"), cash = f.indexOf("現金股利");
    if (ci >= 0 && di >= 0 && cash >= 0) for (const r of t.data || []) {
      const code = String(r[ci]).trim();
      if (CODE_RE.test(code)) out.push({ code, date: rocToIso(r[di]), cash: num(r[cash]) || 0, kind: String(r[ki] || "").replace("除", "").trim() || "息", status: "done", market: "上櫃" });
    }
  }
  return out;
}
async function dividendUpcoming() {
  const a = taipeiToday(), b = new Date(a.getTime() + 120 * 86400e3);
  const d = await fetchJson("https://www.twse.com.tw/exchangeReport/TWT48U?" + qs({ response: "json", startDate: ymd(a), endDate: ymd(b) }));
  const out = [];
  if (d?.stat === "OK") {
    const f = d.fields || [];
    const ci = f.indexOf("股票代號"), di = f.indexOf("除權除息日期"), ki = f.indexOf("除權息"), cash = f.indexOf("現金股利");
    for (const r of d.data || []) {
      const code = String(r[ci]).trim();
      if (CODE_RE.test(code)) out.push({ code, date: rocToIso(r[di]), cash: num(r[cash]), kind: String(r[ki]).trim(), status: "upcoming", market: "上市" });
    }
  }
  return out;
}
async function dividends(a, b, codes) {
  const today = ymd(taipeiToday());
  const want = new Set(codes);
  let events = [];
  for (const [first, last] of monthWindows(a, b < today ? b : today)) {
    const ttl = last >= today.slice(0, 6) + "01" ? 6 * 3600e3 : 30 * 86400e3;
    // 整月全市場事件約數百筆，快取後同月其他代號不必再抓
    const month = await cached(`div:${first}`, ttl, () => dividendMonth(first, last));
    events = events.concat(month.filter((e) => want.has(e.code)));
  }
  if (b >= today) events = events.concat((await cached("div:up", 6 * 3600e3, dividendUpcoming)).filter((e) => want.has(e.code)));
  const lo = `${a.slice(0, 4)}-${a.slice(4, 6)}-${a.slice(6)}`, hi = `${b.slice(0, 4)}-${b.slice(4, 6)}-${b.slice(6)}`;
  const seen = new Set();
  return events.filter((e) => e.date && e.date >= lo && e.date <= hi && !seen.has(e.code + e.date) && seen.add(e.code + e.date))
    .sort((x, y) => x.date.localeCompare(y.date));
}

/* ---------- 路由 ---------- */
function cors(origin, env) {
  const allowed = String(env.ALLOWED_ORIGINS || "").split(",").map((s) => s.trim()).filter(Boolean);
  return origin && allowed.includes(origin) ? origin : null;
}
function json(status, body, origin) {
  const h = { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", Vary: "Origin" };
  if (origin) Object.assign(h, { "Access-Control-Allow-Origin": origin });
  return new Response(JSON.stringify(body), { status, headers: h });
}
function sameKey(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let x = 0;
  for (let i = 0; i < a.length; i++) x |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return x === 0;
}

export default {
  async fetch(request, env) {
    const origin = cors(request.headers.get("Origin"), env);
    if (request.method === "OPTIONS") {
      if (!origin) return new Response(null, { status: 403 });
      return new Response(null, { status: 204, headers: {
        "Access-Control-Allow-Origin": origin, "Access-Control-Allow-Methods": "GET",
        "Access-Control-Allow-Headers": "X-Access-Key, Accept", "Access-Control-Max-Age": "86400", Vary: "Origin" } });
    }
    if (request.method !== "GET") return json(405, { error: "只接受 GET" }, origin);
    const url = new URL(request.url);
    if (url.pathname === "/api/health") return json(200, { ok: true, keyRequired: !!env.ACCESS_KEY }, origin);
    // 金鑰檢查：沒設 ACCESS_KEY 時只靠來源白名單（瀏覽器以外的工具可偽造來源，建議一定要設）
    if (env.ACCESS_KEY && !sameKey(request.headers.get("X-Access-Key") || url.searchParams.get("key") || "", env.ACCESS_KEY))
      return json(401, { error: "存取金鑰錯誤或未填" }, origin);
    if (!env.ACCESS_KEY && !origin) return json(403, { error: "來源不在允許清單" }, origin);
    const p = url.searchParams;
    try {
      if (url.pathname === "/api/quote") {
        const codes = parseCodes(p.get("codes"), 40);
        if (!codes) return json(400, { error: "代號格式錯誤（4–6 碼英數字，最多 40 檔）" }, origin);
        const quotes = await cached("q:" + codes.join(","), 4000, () => quote(codes));
        return json(200, { quotes, fetchedAt: Date.now() }, origin);
      }
      if (url.pathname === "/api/close") {
        const code = String(p.get("code") || "").toUpperCase(), date = p.get("date") || "";
        if (!CODE_RE.test(code) || !DATE_RE.test(date)) return json(400, { error: "參數格式錯誤" }, origin);
        const r = await cached(`c:${code}:${date}`, 3600e3, () => closeOn(code, date));
        return r ? json(200, r, origin) : json(404, { error: "查無該日收盤價" }, origin);
      }
      if (url.pathname === "/api/closes") {
        const date = p.get("date") || "", codes = parseCodes(p.get("codes"), 200);
        if (!DATE_RE.test(date) || !codes) return json(400, { error: "參數格式錯誤（date=YYYYMMDD，codes 最多 200 檔）" }, origin);
        const r = await closesFrom(date, codes);
        return r ? json(200, r, origin) : json(404, { error: "該日之後 10 天內沒有收盤資料（可能尚未收盤）" }, origin);
      }
      if (url.pathname === "/api/dividends") {
        const a = p.get("from") || "", b = p.get("to") || "", codes = parseCodes(p.get("codes"), 300);
        if (!DATE_RE.test(a) || !DATE_RE.test(b) || a > b || !codes) return json(400, { error: "參數格式錯誤（from/to=YYYYMMDD，codes 最多 300 檔）" }, origin);
        if ((+b.slice(0, 4)) * 12 + (+b.slice(4, 6)) - (+a.slice(0, 4)) * 12 - (+a.slice(4, 6)) >= MAX_DIV_MONTHS)
          return json(400, { error: `查詢區間最長 ${MAX_DIV_MONTHS} 個月` }, origin);
        return json(200, { events: await dividends(a, b, codes) }, origin);
      }
      return json(404, { error: "not found" }, origin);
    } catch (e) {
      if (e instanceof Upstream) return json(502, { error: e.message }, origin);
      console.error(e);
      return json(500, { error: "代理內部錯誤" }, origin);
    }
  },
};
