// Offline shell; data is always fetched fresh (network-first) and cached as a fallback.
const CACHE = "dca-signals-v2.5.2";
const SHELL = ["./", "index.html", "manifest.webmanifest", "icon.svg", "icon-192.png"];
self.addEventListener("install", e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL))); self.skipWaiting(); });
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))));
  self.clients.claim();
});
self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;   // never cache GitHub API calls
  e.respondWith(fetch(e.request, { cache: "no-store" }).then(r => {
    const copy = r.clone(); caches.open(CACHE).then(c => c.put(url.pathname, copy)); return r;
  }).catch(() => caches.match(url.pathname)));
});

// ---- built-in notifications (Web Push from the engine, see engine/webpush.py)
self.addEventListener("push", e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { body: e.data ? e.data.text() : "" }; }
  e.waitUntil(self.registration.showNotification(d.title || "DCA Signals", {
    body: d.body || "", icon: "icon-192.png", badge: "icon-192.png", tag: d.tag || "dca", renotify: true,
    requireInteraction: !!d.urgent, data: { url: d.url || self.registration.scope }
  }));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || self.registration.scope;
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(ws => {
    for (const w of ws) if (w.url.startsWith(self.registration.scope) && "focus" in w) {
      return w.focus().then(c => (c && c.navigate ? c.navigate(url).catch(() => c) : c));
    }
    return self.clients.openWindow(url);
  }));
});
