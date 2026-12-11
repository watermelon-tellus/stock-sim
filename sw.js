/* 持倉行情牆 Service Worker
 * - 網頁本體：先走網路（3 秒逾時），失敗時用快取 → 離線也能開，連線時拿到最新版
 * - 字型、圖示、manifest：快取優先
 * - api/（本機代理）：只走網路；Worker 在別的網域，不經過這裡；離線時回傳 503 JSON，網頁會沿用上次報價
 */
const VERSION = "v12-2026-12-11";
const CACHE = `stock-sim-${VERSION}`;
// 相對於 service worker 所在位置，所以放在 GitHub Pages 子路徑（/repo/）也能用
const BASE = new URL("./", self.location).pathname;
const SHELL = ["", "manifest.webmanifest", "assets/fonts/chivo-mono-latin.woff2", "assets/fonts/chivo-mono-latin-ext.woff2",
  "icons/icon-192.png", "icons/icon-512.png", "icons/maskable-512.png", "icons/apple-touch-icon.png"].map((p) => BASE + p);

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith("stock-sim-") && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

function timeout(ms) { return new Promise((_, reject) => setTimeout(() => reject(new Error("timeout")), ms)); }

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  if (url.pathname.startsWith(BASE + "api/")) {
    event.respondWith(fetch(req).catch(() => new Response(JSON.stringify({ error: "離線中，無法取得報價" }), {
      status: 503, headers: { "Content-Type": "application/json; charset=utf-8" },
    })));
    return;
  }

  if (req.mode === "navigate" || url.pathname === BASE || url.pathname === BASE + "index.html") {
    event.respondWith((async () => {
      try {
        const res = await Promise.race([fetch(req), timeout(3000)]);
        if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(BASE, copy)); }
        return res;
      } catch {
        return (await caches.match(BASE)) || new Response("離線且尚未快取，請連線後再開一次。", { status: 503, headers: { "Content-Type": "text/plain; charset=utf-8" } });
      }
    })());
    return;
  }

  event.respondWith(caches.match(req).then((hit) => hit || fetch(req).then((res) => {
    if (res.ok && SHELL.includes(url.pathname)) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
    return res;
  })));
});

/* 點通知時回到（或開啟）網頁 */
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
    for (const c of list) if ("focus" in c) return c.focus();
    return self.clients.openWindow(BASE);
  }));
});
