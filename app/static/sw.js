/* Spendable service worker: offline pages, app shell cache, push notifications.
 *
 * Privacy: pages you open are kept in this device's cache so they work offline.
 * The cache is wiped on sign-out (Clear-Site-Data plus a message from the page)
 * and whenever a different person signs in. Account, admin, sign-in, receipt and
 * tax export pages, and any download, are never cached. */
const SHELL = 'ft-shell-v7';
const PAGES = 'ft-pages-v1';
const SHELL_FILES = ['/static/style.css', '/static/app.js', '/static/icons/icon-192.png', '/static/icons/icon.svg', '/static/icons/mark.svg', '/offline'];
const NEVER_CACHE = /^\/(login|logout|setup|account|admin|receipts|push|api|done|import|bulk|manifest|tax\/|business\/(tax\/|\d+\/(tax|receipts|logo|import|bulk|recurring))|transactions\.csv)/;

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => c.addAll(SHELL_FILES)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k !== SHELL && k !== PAGES).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('message', (e) => {
  if (e.data && e.data.type === 'clear') e.waitUntil(caches.delete(PAGES));
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== location.origin) return;

  if (url.pathname.startsWith('/static/')) {
    e.respondWith(caches.open(SHELL).then(async (cache) => {
      const hit = await cache.match(req);
      if (url.searchParams.has('v')) {
        // A fingerprinted link never changes: use the saved copy if there is one.
        if (hit) return hit;
        try {
          const res = await fetch(req);
          if (res.ok) {
            // Keep only the newest version of each file.
            for (const old of await cache.keys()) {
              const u = new URL(old.url);
              if (u.pathname === url.pathname && u.search !== url.search) cache.delete(old);
            }
            cache.put(req, res.clone());
          }
          return res;
        } catch (err) {
          return (await cache.match(req, { ignoreSearch: true })) || Response.error();
        }
      }
      // No fingerprint: stale-while-revalidate.
      const fresh = fetch(req).then((res) => { if (res.ok) cache.put(req, res.clone()); return res; })
        .catch(() => hit || cache.match(req, { ignoreSearch: true }));
      return hit || fresh;
    }));
    return;
  }

  if (req.mode !== 'navigate') return;
  if (NEVER_CACHE.test(url.pathname)) {
    e.respondWith(fetch(req).catch(() => caches.match('/offline', { cacheName: SHELL })));
    return;
  }
  // Network first; keep a copy for offline use. A redirect (e.g. to sign-in) is never stored.
  e.respondWith(fetch(req).then((res) => {
    if (res.ok && !res.redirected && res.type === 'basic'
        && (res.headers.get('content-type') || '').startsWith('text/html')
        && !res.headers.has('content-disposition')) {
      const copy = res.clone();
      caches.open(PAGES).then((c) => c.put(req, copy));
    }
    return res;
  }).catch(async () => (await caches.match(req, { cacheName: PAGES }))
    || (await caches.match('/offline', { cacheName: SHELL }))));
});

self.addEventListener('push', (e) => {
  let data = {};
  try { data = e.data ? e.data.json() : {}; } catch (_) { data = { body: e.data && e.data.text() }; }
  e.waitUntil(self.registration.showNotification(data.title || 'Spendable', {
    body: data.body || '',
    tag: data.tag || undefined,
    icon: '/static/icons/icon-192.png',
    badge: '/static/icons/badge-96.png',
    data: { url: data.url || '/' },
  }));
});

self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  const target = new URL((e.notification.data && e.notification.data.url) || '/', location.origin);
  if (target.origin !== location.origin) return;
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((list) => {
    for (const c of list) {
      if ('focus' in c) { c.navigate(target.href); return c.focus(); }
    }
    return self.clients.openWindow(target.href);
  }));
});
