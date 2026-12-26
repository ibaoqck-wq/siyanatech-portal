'use strict';

const offlineCache = 'siyanatech-public-offline-v1';
const offlinePage = '/offline.html';
const publicFiles = [offlinePage, '/portal.css'];
const publicFileSet = new Set(publicFiles);

self.addEventListener('install', (event) => {
    event.waitUntil((async () => {
        const cache = await caches.open(offlineCache);
        await cache.addAll(publicFiles.map((path) => new Request(new URL(path, self.location.origin), {
            cache: 'reload', credentials: 'omit', redirect: 'error'
        })));
    })());
});

self.addEventListener('activate', (event) => {
    event.waitUntil((async () => {
        const keys = await caches.keys();
        await Promise.all(keys.filter((key) => key.startsWith('siyanatech-public-offline-')
            && key !== offlineCache).map((key) => caches.delete(key)));
        await self.clients.claim();
    })());
});

async function portalNavigation(request) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 7500);
    try {
        const response = await fetch(request, {signal: controller.signal});
        if (response.status < 500) return response;
    } catch (_) {
        // The cached document contains public connection guidance only.
    } finally {
        clearTimeout(timeout);
    }
    const cache = await caches.open(offlineCache);
    return (await cache.match(offlinePage)) ?? new Response('Connection unavailable', {
        status: 503, headers: {'Content-Type': 'text/plain; charset=utf-8'}
    });
}

self.addEventListener('fetch', (event) => {
    const {request} = event;
    const url = new URL(request.url);
    if (request.method !== 'GET' || url.origin !== self.location.origin) return;
    if (request.mode === 'navigate' && url.pathname === '/') {
        event.respondWith(portalNavigation(request));
    } else if (!url.search && publicFileSet.has(url.pathname)) {
        event.respondWith(fetch(request).catch(async () => {
            const cache = await caches.open(offlineCache);
            return (await cache.match(request)) ?? Response.error();
        }));
    }
});
