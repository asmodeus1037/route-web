var CACHE = 'route-master-v16';

self.addEventListener('install', function() {
    self.skipWaiting();
});

self.addEventListener('activate', function(event) {
    event.waitUntil(caches.keys().then(function(keys) {
        return Promise.all(keys.filter(function(key) {
            return key.indexOf('route-master-') === 0 && key !== CACHE;
        }).map(function(key) {
            return caches.delete(key);
        }));
    }).then(function() {
        return self.clients.claim();
    }));
});

self.addEventListener('fetch', function(event) {
    var request = event.request;
    if (request.method !== 'GET') return;
    var url = new URL(request.url);
    if (url.origin !== self.location.origin) return;
    if (url.pathname.indexOf('/api/') === 0 || url.pathname.indexOf('/data/') === 0
        || url.pathname === '/static/app.py') return;

    var canCache = url.pathname.indexOf('/static/') === 0
        || url.pathname === '/login'
        || url.pathname === '/manifest.json'
        || url.pathname.indexOf('/master/') === 0;

    event.respondWith(
        fetch(request).then(function(response) {
            if (response && response.ok && canCache) {
                var copy = response.clone();
                caches.open(CACHE).then(function(cache) {
                    cache.put(request, copy);
                });
            }
            return response;
        }).catch(function() {
            return caches.open(CACHE).then(function(cache) {
                return cache.match(request);
            });
        })
    );
});
