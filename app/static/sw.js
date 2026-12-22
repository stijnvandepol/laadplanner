/* Service worker: lets the dashboard be installed and keeps the static shell for a flaky connection.
   The server fills in the app version in the cache name below, so every release gets its own cache and the old one is
   deleted on activate. Static files go network-first: a new release always wins, the cache is only the fallback.
   Nothing under /api/ is ever cached or answered from the cache (plans and measurements must be live). */
const CACHE = 'laadplanner-__VERSION__';
const SHELL = ['/', '/index.html', '/style.css', '/i18n.js', '/grafiek.js', '/bridge-tools.js', '/start.js', '/wizard.js', '/ai.js', '/overzicht.js', '/app.js',
  '/i18n/nl.json', '/i18n/en.json', '/manifest.webmanifest', '/icons/icon.svg', '/icons/icon-192.png', '/icons/icon-512.png',
  '/icons/apple-touch-icon.png'];

self.addEventListener('install', event => {
  // a file that cannot be fetched (for example behind a password prompt) must not block the install
  event.waitUntil(caches.open(CACHE).then(c => Promise.all(SHELL.map(u => c.add(new Request(u, { cache: 'reload' })).catch(() => {})))).then(() => self.skipWaiting()));
});

self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

self.addEventListener('fetch', event => {
  const req = event.request, url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== self.location.origin || url.pathname.startsWith('/api/') || url.pathname === '/health') return;  // the network handles it
  event.respondWith(fetch(req).then(res => {
    if (res.ok && res.type === 'basic') { event.waitUntil(caches.open(CACHE).then(c => c.put(req, res.clone())).catch(() => {})); }
    return res;
  }).catch(() => caches.match(req, { ignoreSearch: true }).then(hit => hit || (req.mode === 'navigate' ? caches.match('/index.html') : Response.error()))));
});
