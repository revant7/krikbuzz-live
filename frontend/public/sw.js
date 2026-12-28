const SHELL_CACHE = 'krikbuzz-shell-v1'
const DATA_CACHE = 'krikbuzz-scorecard-v1'
const SHELL = ['/', '/manifest.webmanifest', '/favicon.svg', '/config.js']

self.addEventListener('install', event => {
  event.waitUntil(caches.open(SHELL_CACHE).then(cache => cache.addAll(SHELL)))
  self.skipWaiting()
})

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys => Promise.all(
      keys.filter(key => ![SHELL_CACHE, DATA_CACHE].includes(key)).map(key => caches.delete(key)),
    )),
  )
  self.clients.claim()
})

self.addEventListener('fetch', event => {
  const request = event.request
  if (request.method !== 'GET') return
  const url = new URL(request.url)

  if (url.pathname === '/config.js') {
    event.respondWith(
      fetch(request, { cache: 'no-store' }).then(response => {
        if (!response.ok) return response
        const copy = response.clone()
        return caches.open(SHELL_CACHE)
          .then(cache => cache.put(request, copy))
          .catch(error => {
            console.warn('Unable to cache runtime configuration', error)
          })
          .then(() => response)
      }).catch(async () => (await caches.match(request)) || Response.error()),
    )
    return
  }

  if (url.pathname.startsWith('/api/matches')) {
    event.respondWith(
      fetch(request).then(response => {
        if (response.ok) {
          const copy = response.clone()
          caches.open(DATA_CACHE).then(cache => cache.put(request, copy))
        }
        return response
      }).catch(async () => (await caches.match(request)) || Response.error()),
    )
    return
  }

  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(() => caches.match('/')))
    return
  }

  if (url.origin === self.location.origin) {
    event.respondWith(
      caches.match(request).then(cached => cached || fetch(request).then(response => {
        if (response.ok) {
          const copy = response.clone()
          caches.open(SHELL_CACHE).then(cache => cache.put(request, copy))
        }
        return response
      })),
    )
  }
})
