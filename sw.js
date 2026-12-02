// Offline shell; data is always fetched fresh (network-first) and cached as a fallback.
const CACHE = "dca-signals-v2.3.0";
const SHELL = ["./", "index.html", "manifest.webmanifest", "icon.svg"];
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
