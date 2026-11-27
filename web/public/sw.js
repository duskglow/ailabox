// Neutron's service worker: lets the app open offline and shows new-mail notifications.
//
// Only the app's shell is cached: the page and its hashed scripts, styles and icons.
// Mail and anything else from /api/ always goes to the network and is never stored here.

const CACHE = 'neutron-shell-v1'

self.addEventListener('install', () => self.skipWaiting())

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      for (const key of await caches.keys()) {
        if (key !== CACHE) await caches.delete(key)
      }
      await self.clients.claim()
    })(),
  )
})

self.addEventListener('fetch', (event) => {
  const request = event.request
  if (request.method !== 'GET') return
  const url = new URL(request.url)
  if (url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return

  if (request.mode === 'navigate') {
    // The page: the network first (to pick up new versions), the saved copy offline.
    event.respondWith(
      (async () => {
        try {
          const fresh = await fetch(request)
          if (fresh.ok) {
            const cache = await caches.open(CACHE)
            await cache.put('/', fresh.clone())
          }
          return fresh
        } catch {
          return (await caches.match('/')) ?? Response.error()
        }
      })(),
    )
    return
  }

  if (url.pathname.startsWith('/assets/') || /\.(svg|png|webmanifest)$/.test(url.pathname)) {
    // Hashed assets never change; icons rarely do.
    event.respondWith(
      (async () => {
        const cached = await caches.match(request)
        if (cached) return cached
        const fresh = await fetch(request)
        if (fresh.ok) (await caches.open(CACHE)).put(request, fresh.clone())
        return fresh
      })(),
    )
  }
})

self.addEventListener('push', (event) => {
  let data = {}
  try {
    data = event.data ? event.data.json() : {}
  } catch {
    data = { title: 'Neutron', body: 'New mail' }
  }
  event.waitUntil(
    (async () => {
      if (typeof data.unread === 'number' && 'setAppBadge' in self.navigator) {
        try {
          await (data.unread > 0 ? self.navigator.setAppBadge(data.unread) : self.navigator.clearAppBadge())
        } catch {
          // badges aren't available everywhere
        }
      }
      await self.registration.showNotification(data.title || 'Neutron', {
        body: data.body || '',
        icon: '/icon-192.png',
        badge: '/icon-192.png',
        tag: data.test ? 'neutron-test' : 'neutron-mail',
        renotify: true,
        data: { thread: data.thread || null },
      })
    })(),
  )
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const thread = event.notification.data && event.notification.data.thread
  const url = thread ? `/?thread=${encodeURIComponent(thread)}` : '/'
  event.waitUntil(
    (async () => {
      const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      for (const client of windows) {
        if (new URL(client.url).origin === self.location.origin) {
          await client.focus()
          client.postMessage({ type: 'open-thread', thread })
          return
        }
      }
      await self.clients.openWindow(url)
    })(),
  )
})
