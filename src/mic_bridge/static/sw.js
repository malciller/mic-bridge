// Deliberately caches nothing: the page must always be fresh.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.clients.claim());
self.addEventListener('fetch', () => { /* pass through */ });
