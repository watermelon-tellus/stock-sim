"""股票/ETF 模擬器 本機代理（僅用 Python 標準函式庫）

用途：證交所 / 櫃買中心的報價 API 沒有 CORS 標頭，瀏覽器無法直接呼叫。
本程式同時提供網頁與兩個白名單 API，只會連到 twse.com.tw / tpex.org.tw。

    python stock-proxy.py            # 只限本機：http://127.0.0.1:8765/
    python stock-proxy.py --lan      # 讓同一 Wi-Fi 的手機也能開（請只在信任的網路使用）

API
    GET /api/quote?codes=0050,2330          即時報價（MIS，約 5 秒延遲）
    GET /api/close?code=0050&date=20261209  指定日收盤價（上市/上櫃日成交資訊）
    GET /api/closes?date=20261201&codes=2412,0050
                                            該日（休市則順延）多檔收盤價，月度名單的進場/期末價
    GET /api/dividends?from=20260101&to=20261231&codes=0056,00878
                                            期間內的除權息事件（已除＋已公告即將除息）
    GET /api/daily?code=2330                近兩個月每日開高低收與成交量（TAIEX＝加權指數、TPEX＝櫃買指數）
    GET /api/names                          上市＋上櫃全部代號與名稱（搜尋用）
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PAGE = "index.html"
# 只對外提供這些檔案：沒有目錄瀏覽，也不可能路徑穿越
STATIC = {
    "/": (ROOT / PAGE, "text/html; charset=utf-8"),
    "/index.html": (ROOT / PAGE, "text/html; charset=utf-8"),
    "/assets/fonts/chivo-mono-latin.woff2": (ROOT / "assets/fonts/chivo-mono-latin.woff2", "font/woff2"),
    "/assets/fonts/chivo-mono-latin-ext.woff2": (ROOT / "assets/fonts/chivo-mono-latin-ext.woff2", "font/woff2"),
    # PWA
    "/manifest.webmanifest": (ROOT / "manifest.webmanifest", "application/manifest+json; charset=utf-8"),
    "/sw.js": (ROOT / "sw.js", "text/javascript; charset=utf-8"),
    "/icons/icon-192.png": (ROOT / "icons/icon-192.png", "image/png"),
    "/icons/icon-512.png": (ROOT / "icons/icon-512.png", "image/png"),
    "/icons/maskable-512.png": (ROOT / "icons/maskable-512.png", "image/png"),
    "/icons/apple-touch-icon.png": (ROOT / "icons/apple-touch-icon.png", "image/png"),
}
CODE_RE = re.compile(r"^[0-9A-Z]{4,6}$")
DATE_RE = re.compile(r"^\d{8}$")
MAX_CODES = 40
UA = "Mozilla/5.0 (personal portfolio simulator)"
SSL_CTX = ssl.create_default_context()
# 大盤指數在 MIS 的頻道與顯示名稱
INDEX = {"TAIEX": ("tse", "t00", "加權指數"), "TPEX": ("otc", "o00", "櫃買指數")}
INDEX_BY_CH = {ch: code for code, (_, ch, _) in INDEX.items()}

_cache: dict[str, tuple[float, object]] = {}
_cache_lock = threading.Lock()


def cached(key: str, ttl: float, fn):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _cache_lock:
        _cache[key] = (now, value)
        if len(_cache) > 500:  # 簡單上限，避免長時間執行時無限成長
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:250]:
                _cache.pop(k, None)
    return value


_throttle_lock = threading.Lock()
_last_hit = [0.0]
MIN_GAP = 1.5  # 證交所歷史資料對短時間大量請求會暫時封鎖 IP，間隔至少 1.5 秒


def fetch_json(url: str) -> object:
    if "mis.twse" not in url:  # 即時報價不節流；歷史/全市場資料節流
        with _throttle_lock:
            wait = MIN_GAP - (time.time() - _last_hit[0])
            if wait > 0:
                time.sleep(wait)
            _last_hit[0] = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    live = "mis.twse" in url
    tries = 2 if live else 3
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(req, timeout=10, context=SSL_CTX) as resp:
                return json.loads(resp.read(8_000_000).decode("utf-8", "replace"))
        except urllib.error.HTTPError:  # 交易所明確拒絕（如 403）：不重試
            raise
        except json.JSONDecodeError:  # 偶爾回傳空白或 HTML（瞬間限流）
            if attempt == tries:
                raise urllib.error.URLError("交易所回應不是 JSON")
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            # 證交所偶爾有單次連線卡住，重試通常立刻成功；即時報價下一輪就會更新，不重試
            if live or attempt == tries:
                raise
        time.sleep(0.8 if live else MIN_GAP)


def num(text) -> float | None:
    try:
        v = float(str(text).replace(",", ""))
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def first_level(levels) -> float | None:
    return num(str(levels or "").split("_")[0])


def quote(codes: list[str]) -> list[dict]:
    channels = "|".join(f"{INDEX[c][0]}_{INDEX[c][1]}.tw" if c in INDEX else f"tse_{c}.tw|otc_{c}.tw" for c in codes)
    url = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp?" + urllib.parse.urlencode(
        {"ex_ch": channels, "json": "1", "delay": "0", "_": int(time.time() * 1000)}
    )
    data = fetch_json(url)
    out = []
    for m in data.get("msgArray", []) if isinstance(data, dict) else []:
        code = INDEX_BY_CH.get(str(m.get("c", "")), str(m.get("c", "")).upper())
        if not CODE_RE.match(code):
            continue
        last = num(m.get("z"))
        bid, ask = first_level(m.get("b")), first_level(m.get("a"))
        prev = num(m.get("y"))
        # 盤中某些時刻 z 為 "-"（該 tick 無成交）：改用買賣價中點並標示
        price, basis = last, "trade"
        if price is None and bid and ask:
            price, basis = round((bid + ask) / 2, 2), "mid"
        elif price is None and (bid or ask):
            price, basis = bid or ask, "bidask"
        elif price is None:
            price, basis = prev, "prevclose"
        out.append({
            "code": code,
            "name": INDEX[code][2] if code in INDEX else m.get("n", ""),
            "market": "指數" if code in INDEX else "上市" if m.get("ex") == "tse" else "上櫃",
            "volume": None if code in INDEX else num(m.get("v")),   # 累積成交量（張）
            "price": price,
            "basis": basis,
            "prevClose": prev,
            "open": num(m.get("o")),
            "high": num(m.get("h")),
            "low": num(m.get("l")),
            "date": m.get("d", ""),
            "time": m.get("t", ""),
        })
    return out


def close_on(code: str, date: str) -> dict | None:
    """回傳 date 當天（若休市則為之前最近交易日）的收盤價。"""
    y, mth, d = date[:4], date[4:6], date[6:]
    roc = f"{int(y) - 1911}/{mth}/{d}"

    def pick(rows, close_idx):
        best = None
        for row in rows:
            if row[0] <= roc and num(row[close_idx]):
                best = row
        return best

    twse = fetch_json(
        "https://www.twse.com.tw/exchangeReport/STOCK_DAY?"
        + urllib.parse.urlencode({"response": "json", "date": date, "stockNo": code})
    )
    if isinstance(twse, dict) and twse.get("stat") == "OK":
        row = pick(twse.get("data", []), 6)
        if row:
            return {"code": code, "date": row[0], "close": num(row[6]), "market": "上市"}
    tpex = fetch_json(
        "https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock?"
        + urllib.parse.urlencode({"code": code, "date": f"{y}/{mth}/{d}", "response": "json"})
    )
    tables = tpex.get("tables", []) if isinstance(tpex, dict) else []
    if tables:
        row = pick(tables[0].get("data", []), 6)
        if row:
            return {"code": code, "date": row[0], "close": num(row[6]), "market": "上櫃"}
    return None


def snum(text) -> float | None:
    """有正負號的數字：'+30.00'、'-38.00'、'X0.00'（除權息）"""
    try:
        return float(re.sub(r"[,+X\s]", "", str(text)))
    except (TypeError, ValueError):
        return None


def _months_back(n: int) -> list[str]:
    from datetime import date as _d
    t = _d.today()
    out = []
    y, m = t.year, t.month
    for _ in range(n):
        out.append(f"{y}{m:02d}01")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out[::-1]


def _month_rows(code: str, first: str) -> tuple[str, str, list[dict]] | None:
    """某檔某月的每日行情；回傳 (名稱, 市場, rows)。查無回傳 None。"""
    y, mth = first[:4], first[4:6]
    if code == "TAIEX":
        d = fetch_json("https://www.twse.com.tw/rwd/zh/TAIEX/MI_5MINS_HIST?"
                       + urllib.parse.urlencode({"date": first, "response": "json"}))
        rows = [{"date": _roc_to_iso(r[0]), "open": num(r[1]), "high": num(r[2]), "low": num(r[3]), "close": num(r[4]),
                 "change": None, "volume": None} for r in (d.get("data") or [] if isinstance(d, dict) else [])]
        return INDEX[code][2], "指數", rows
    if code == "TPEX":
        d = fetch_json("https://www.tpex.org.tw/www/zh-tw/indexInfo/inx?"
                       + urllib.parse.urlencode({"date": f"{y}/{mth}/01", "response": "json"}))
        tables = d.get("tables", []) if isinstance(d, dict) else []
        rows = [{"date": str(r[0]).replace("/", "-"), "open": num(r[1]), "high": num(r[2]), "low": num(r[3]), "close": num(r[4]),
                 "change": snum(r[5]), "volume": None} for r in (tables[0].get("data", []) if tables else [])]
        return INDEX[code][2], "指數", rows
    known = _names_cache.get(code)
    if not known or known[1] == "上市":
        d = fetch_json("https://www.twse.com.tw/exchangeReport/STOCK_DAY?"
                       + urllib.parse.urlencode({"response": "json", "date": first, "stockNo": code}))
        if isinstance(d, dict) and d.get("stat") == "OK":
            m = re.search(rf"{code}\s+(\S+)", d.get("title", ""))
            rows = [{"date": _roc_to_iso(r[0]), "open": num(r[3]), "high": num(r[4]), "low": num(r[5]), "close": num(r[6]),
                     "change": snum(r[7]), "volume": (num(r[1]) or 0) / 1000} for r in d.get("data", [])]
            return (m.group(1) if m else ""), "上市", rows
        if known:
            return None
    d = fetch_json("https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock?"
                   + urllib.parse.urlencode({"code": code, "date": f"{y}/{mth}/01", "response": "json"}))
    tables = d.get("tables", []) if isinstance(d, dict) else []
    if tables and tables[0].get("data"):
        m = re.search(rf"{code}\s+(\S+)", tables[0].get("subtitle", ""))
        rows = [{"date": _roc_to_iso(r[0]), "open": num(r[3]), "high": num(r[4]), "low": num(r[5]), "close": num(r[6]),
                 "change": snum(r[7]), "volume": num(r[1])} for r in tables[0]["data"]]   # 上櫃單位已是千股＝張
        return (m.group(1) if m else ""), "上櫃", rows
    return None


def daily(code: str) -> dict | None:
    """近兩個月每日行情（新到舊排序前由舊到新），漲跌缺值時以前一日收盤推算。"""
    name, market, rows = "", "", []
    months = _months_back(2)
    for i, first in enumerate(months):
        ttl = 600 if i == len(months) - 1 else 86400
        got = cached(f"d:{code}:{first}", ttl, lambda f=first: _month_rows(code, f))
        if got:
            name, market = got[0] or name, got[1]
            rows += [r for r in got[2] if r["date"] and r["close"]]
    if not rows:
        return None
    rows.sort(key=lambda r: r["date"])
    for a, b in zip(rows, rows[1:]):
        if b["change"] is None:
            b["change"] = round(b["close"] - a["close"], 2)
    return {"code": code, "name": name or _names_cache.get(code, ("",))[0], "market": market, "rows": rows}


_names_cache: dict[str, tuple[str, str]] = {}
LISTED_RE = re.compile(r"^(\d{4}[A-Z]?|00\d{2,4}[A-Z]?)$")


def stock_names() -> dict[str, tuple[str, str]]:
    """上市＋上櫃全部代號 → (名稱, 市場)；交易所 OpenAPI 每日更新。"""
    out: dict[str, tuple[str, str]] = {}
    for url, ck, nk, market in (
        ("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", "Code", "Name", "上市"),
        ("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes", "SecuritiesCompanyCode", "CompanyName", "上櫃"),
    ):
        try:
            data = fetch_json(url)
        except (urllib.error.URLError, TimeoutError, socket.timeout):
            continue
        for row in data if isinstance(data, list) else []:
            code = str(row.get(ck, "")).strip().upper()
            if LISTED_RE.match(code) and code not in out:   # 只收股票與 ETF，排除權證等
                out[code] = (str(row.get(nk, "")).strip()[:20], market)
    if out:
        _names_cache.clear()
        _names_cache.update(out)
    return out


def market_closes(date: str) -> dict[str, float]:
    """某一天上市＋上櫃全部股票（含 ETF）的收盤價；休市回傳空 dict。"""
    out: dict[str, float] = {}
    twse = fetch_json(
        "https://www.twse.com.tw/exchangeReport/MI_INDEX?"
        + urllib.parse.urlencode({"response": "json", "date": date, "type": "ALLBUT0999"})
    )
    for table in twse.get("tables", []) if isinstance(twse, dict) else []:
        fields = table.get("fields") or []
        if "證券代號" in fields and "收盤價" in fields:
            ci, pi = fields.index("證券代號"), fields.index("收盤價")
            for row in table.get("data", []):
                v = num(row[pi])
                if v and CODE_RE.match(str(row[ci]).strip()):
                    out[str(row[ci]).strip()] = v
            break
    if not out:  # 上市休市則上櫃也休市，省下一次請求
        return out
    tpex = fetch_json(
        "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?"
        + urllib.parse.urlencode({"date": f"{date[:4]}/{date[4:6]}/{date[6:]}", "response": "json"})
    )
    tables = tpex.get("tables", []) if isinstance(tpex, dict) else []
    if tables:
        for row in tables[0].get("data", []):
            v = num(row[2]) if len(row) > 2 else None
            if v and CODE_RE.match(str(row[0]).strip()):
                out[str(row[0]).strip()] = v
    return out


def closes_from(date: str) -> dict | None:
    """date 當天收盤；若休市，往後找第一個交易日（最多 10 天）。"""
    from datetime import date as _d, timedelta, datetime
    day = datetime.strptime(date, "%Y%m%d").date()
    for _ in range(11):
        if day > _d.today() + timedelta(days=1):
            return None
        if day.weekday() < 5:
            key = day.strftime("%Y%m%d")
            ttl = 600 if day >= _d.today() - timedelta(days=1) else 86400 * 7
            closes = cached("m:" + key, ttl, lambda k=key: market_closes(k))
            if closes:
                return {"date": day.isoformat(), "closes": closes}
        day += timedelta(days=1)
    return None


def _roc_to_iso(text: str) -> str | None:
    """'115年07月21日' 或 '115/07/21' → '2026-07-21'"""
    m = re.match(r"^\s*(\d{2,3})\D+(\d{1,2})\D+(\d{1,2})", str(text))
    if not m:
        return None
    return f"{int(m[1]) + 1911:04d}-{int(m[2]):02d}-{int(m[3]):02d}"


def _month_windows(start: str, end: str):
    from datetime import date as _d
    y, m = int(start[:4]), int(start[4:6])
    ey, em = int(end[:4]), int(end[4:6])
    while (y, m) <= (ey, em):
        first = _d(y, m, 1)
        nxt = _d(y + 1, 1, 1) if m == 12 else _d(y, m + 1, 1)
        yield first.strftime("%Y%m%d"), _d.fromordinal(nxt.toordinal() - 1).strftime("%Y%m%d")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def dividend_month(first: str, last: str) -> list[dict]:
    """單月的已除權息事件（上市 TWT49U＋上櫃 exDailyQ）。"""
    out = []
    twse = fetch_json(
        "https://www.twse.com.tw/exchangeReport/TWT49U?"
        + urllib.parse.urlencode({"response": "json", "startDate": first, "endDate": last})
    )
    if isinstance(twse, dict) and twse.get("stat") == "OK":
        f = twse.get("fields", [])
        ci, di, vi, ti = f.index("股票代號"), f.index("資料日期"), f.index("權值+息值"), f.index("權/息")
        for r in twse.get("data", []):
            code, kind = str(r[ci]).strip(), str(r[ti]).strip()
            v = num(r[vi])
            if CODE_RE.match(code) and v:
                # 上市「權息」只公布合計值，現金部分需使用者確認
                out.append({"code": code, "date": _roc_to_iso(r[di]), "cash": v if kind == "息" else None,
                            "total": v, "kind": kind, "status": "done", "market": "上市"})
    tpex = fetch_json(
        "https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ?"
        + urllib.parse.urlencode({"startDate": f"{first[:4]}/{first[4:6]}/{first[6:]}",
                                  "endDate": f"{last[:4]}/{last[4:6]}/{last[6:]}", "response": "json"})
    )
    tables = tpex.get("tables", []) if isinstance(tpex, dict) else []
    if tables:
        f = tables[0].get("fields", [])
        try:
            ci, di, ki, cash_i, stk_i = f.index("代號"), f.index("除權息日期"), f.index("權/息"), f.index("現金股利"), f.index("每仟股無償配股")
        except ValueError:
            ci = None
        for r in tables[0].get("data", []) if ci is not None else []:
            code = str(r[ci]).strip()
            if not CODE_RE.match(code):
                continue
            out.append({"code": code, "date": _roc_to_iso(r[di]), "cash": num(r[cash_i]) or 0.0,
                        "stockPer1000": num(r[stk_i]) or 0.0, "kind": str(r[ki]).replace("除", "").strip() or "息",
                        "status": "done", "market": "上櫃"})
    return out


def dividend_upcoming() -> list[dict]:
    """證交所預告的除權息（今天起約 4 個月），現金股利可能尚未公告。"""
    from datetime import date as _d, timedelta
    a, b = _d.today(), _d.today() + timedelta(days=120)
    d = fetch_json(
        "https://www.twse.com.tw/exchangeReport/TWT48U?"
        + urllib.parse.urlencode({"response": "json", "startDate": a.strftime("%Y%m%d"), "endDate": b.strftime("%Y%m%d")})
    )
    out = []
    if isinstance(d, dict) and d.get("stat") == "OK":
        f = d.get("fields", [])
        ci, di, ki, cash_i, stk_i = f.index("股票代號"), f.index("除權除息日期"), f.index("除權息"), f.index("現金股利"), f.index("無償配股率")
        for r in d.get("data", []):
            code = str(r[ci]).strip()
            if CODE_RE.match(code):
                out.append({"code": code, "date": _roc_to_iso(r[di]), "cash": num(r[cash_i]), "stockRatio": num(r[stk_i]) or 0.0,
                            "kind": str(r[ki]).strip(), "status": "upcoming", "market": "上市"})
    return out


def dividends(start: str, end: str, codes: set[str]) -> list[dict]:
    from datetime import date as _d
    today = _d.today().strftime("%Y%m%d")
    events = []
    for first, last in _month_windows(start, min(end, today)):
        ttl = 3600 * 6 if last >= today[:6] + "01" else 86400 * 30
        events += cached(f"div:{first}", ttl, lambda a=first, b=last: dividend_month(a, b))
    if end >= today:
        events += cached("div:upcoming", 3600 * 6, dividend_upcoming)
    lo, hi = f"{start[:4]}-{start[4:6]}-{start[6:]}", f"{end[:4]}-{end[4:6]}-{end[6:]}"
    seen, out = set(), []
    for e in events:
        key = (e["code"], e["date"])
        if e["code"] in codes and e["date"] and lo <= e["date"] <= hi and key not in seen:
            seen.add(key)
            out.append(e)
    return sorted(out, key=lambda e: e["date"])


def _cors_origin(origin: str) -> str | None:
    """GitHub Pages 上的模擬器可向本機代理拿收盤價與配息（只回傳公開行情資料）"""
    try:
        u = urllib.parse.urlsplit(origin or "")
    except ValueError:
        return None
    return origin if u.scheme == "https" and (u.hostname or "").endswith(".github.io") and not u.path else None


class Handler(BaseHTTPRequestHandler):
    server_version = "StockSim/1.0"

    def _cors_headers(self):
        origin = _cors_origin(self.headers.get("Origin", ""))
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def do_OPTIONS(self):  # 預檢：Chrome 從公開網站連本機時會要求 Allow-Private-Network
        self.send_response(204 if _cors_origin(self.headers.get("Origin", "")) else 403)
        self._cors_headers()
        self.send_header("Access-Control-Allow-Methods", "GET")
        self.send_header("Access-Control-Allow-Headers", "Accept")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, fmt, *args):  # 精簡記錄，不輸出查詢內容以外的資訊
        print(f"[{self.log_date_time_string()}] {self.command} {self.path.split('?')[0]} -> {args[1] if len(args) > 1 else ''}")

    def send_json(self, status: int, payload: object):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self._cors_headers()
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:  # 網頁已重新整理或關閉，沒有人在等這份回應
            self.close_connection = True

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        try:
            if parsed.path == "/api/quote":
                codes = sorted({c.strip().upper() for c in qs.get("codes", [""])[0].split(",") if c.strip()})
                if not codes or len(codes) > MAX_CODES or not all(CODE_RE.match(c) for c in codes):
                    return self.send_json(400, {"error": "代號格式錯誤（4–6 碼英數字，最多 40 檔）"})
                data = cached("q:" + ",".join(codes), 4, lambda: quote(codes))
                return self.send_json(200, {"quotes": data, "fetchedAt": int(time.time() * 1000)})
            if parsed.path == "/api/close":
                code = qs.get("code", [""])[0].upper()
                date = qs.get("date", [""])[0]
                if not CODE_RE.match(code) or not DATE_RE.match(date):
                    return self.send_json(400, {"error": "參數格式錯誤"})
                data = cached(f"c:{code}:{date}", 3600, lambda: close_on(code, date))
                if not data:
                    return self.send_json(404, {"error": "查無該日收盤價"})
                return self.send_json(200, data)
            if parsed.path == "/api/closes":
                date = qs.get("date", [""])[0]
                codes = {c.strip().upper() for c in qs.get("codes", [""])[0].split(",") if c.strip()}
                if not DATE_RE.match(date) or not codes or len(codes) > 200 or not all(CODE_RE.match(c) for c in codes):
                    return self.send_json(400, {"error": "參數格式錯誤（date=YYYYMMDD，codes 最多 200 檔）"})
                data = closes_from(date)
                if not data:
                    return self.send_json(404, {"error": "該日之後 10 天內沒有收盤資料（可能尚未收盤）"})
                return self.send_json(200, {"date": data["date"], "closes": {c: data["closes"].get(c) for c in codes}})
            if parsed.path == "/api/dividends":
                a, b = qs.get("from", [""])[0], qs.get("to", [""])[0]
                codes = {c.strip().upper() for c in qs.get("codes", [""])[0].split(",") if c.strip()}
                if not (DATE_RE.match(a) and DATE_RE.match(b)) or a > b or not codes or len(codes) > 300 \
                        or not all(CODE_RE.match(c) for c in codes):
                    return self.send_json(400, {"error": "參數格式錯誤（from/to=YYYYMMDD，codes 最多 300 檔）"})
                if int(b[:4]) * 12 + int(b[4:6]) - int(a[:4]) * 12 - int(a[4:6]) > 36:
                    return self.send_json(400, {"error": "查詢區間最長 36 個月"})
                return self.send_json(200, {"events": dividends(a, b, codes)})
            if parsed.path == "/api/daily":
                code = qs.get("code", [""])[0].strip().upper()
                if not CODE_RE.match(code):
                    return self.send_json(400, {"error": "代號格式錯誤"})
                data = daily(code)
                if not data:
                    return self.send_json(404, {"error": f"查無 {code} 的每日行情"})
                return self.send_json(200, data)
            if parsed.path == "/api/names":
                data = cached("names", 12 * 3600, stock_names)
                if not data:
                    with _cache_lock:
                        _cache.pop("names", None)   # 失敗不快取，下次再試
                    return self.send_json(502, {"error": "無法取得代號清單"})
                return self.send_json(200, {"names": {c: [n, m] for c, (n, m) in data.items()}})
            if parsed.path in STATIC:
                path, ctype = STATIC[parsed.path]
                body = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_json(404, {"error": "not found"})
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            self.send_json(502, {"error": f"交易所連線失敗：{exc.__class__.__name__}"})
        except Exception as exc:  # 不把堆疊資訊回傳給瀏覽器
            print("error:", repr(exc), flush=True)
            self.send_json(500, {"error": "代理內部錯誤"})


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):  # 瀏覽器自己斷線是正常情況，不印錯誤
            super().handle_error(request, client_address)


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "你的電腦 IP"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--lan", action="store_true", help="監聽 0.0.0.0，讓區網內的手機連線")
    args = ap.parse_args()
    host = "0.0.0.0" if args.lan else "127.0.0.1"
    httpd = Server((host, args.port), Handler)
    print(f"開啟：http://127.0.0.1:{args.port}/")
    if args.lan:
        print(f"手機（同一 Wi-Fi）：http://{lan_ip()}:{args.port}/")
    print("Ctrl+C 結束")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
