// Bumped when a shipped page failed to reach the person using it: the old
// entry is dropped on activate, which is the only way a cached shell updates.
const CACHE_NAME = 'sn-voice-v2';
const ASSETS = ['/static/icon-192.png', '/static/icon-512.png'];

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(CACHE_NAME).then((cache) => cache.addAll(ASSETS))
    );
    self.skipWaiting();
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((keys) =>
            Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
        )
    );
    self.clients.claim();
});

self.addEventListener('fetch', (event) => {
    // Network first for API/WS, cache first for static assets
    if (event.request.url.includes('/ws') || event.request.method !== 'GET') {
        return;
    }
    event.respondWith(
        fetch(event.request).catch(() => caches.match(event.request))
    );
});
