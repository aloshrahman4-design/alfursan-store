/* منتجات الأميرات service worker: the shop opens instantly and still works offline.
   Pages and the product list: network first (always fresh), cache as fallback.
   Product photos, fonts, icons: cache first (they never change). */
const V = "ameerat-v2";
const SHELL = ["./", "index.html", "assets/app.css", "assets/app.js", "assets/icon.svg", "manifest.webmanifest"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(V).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== V).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  const immutable = /\/catalog\/img\//.test(url.pathname) || /fonts\.(googleapis|gstatic)\.com$/.test(url.hostname) || /\.(png|svg|woff2?)$/.test(url.pathname);
  if (immutable) {
    e.respondWith(caches.match(req).then(hit => hit || fetch(req).then(res => {
      if (res.ok || res.type === "opaque") { const copy = res.clone(); caches.open(V).then(c => c.put(req, copy)); }
      return res;
    })));
    return;
  }
  if (url.origin !== location.origin) return;
  const key = url.pathname.endsWith("products.json") ? new Request(url.origin + url.pathname) : req;
  e.respondWith(fetch(req).then(res => {
    if (res.ok) { const copy = res.clone(); caches.open(V).then(c => c.put(key, copy)); }
    return res;
  }).catch(() => caches.match(key).then(hit => hit || caches.match("index.html"))));
});
