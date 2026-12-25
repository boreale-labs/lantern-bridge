// The service worker of the pages, of the accounts' own as of the administration: it is served at the root of each, and
// what it opens stays under its scope. It makes the pages installable and shows the notifications the bridge sends;
// it keeps nothing: the pages are private and are always read from the bridge.
const HOME = new URL(self.registration.scope).pathname; // "/admin/" or "/account/"
self.addEventListener("install", (event) => {
  self.skipWaiting();
  // What a page sends as it goes (the last words of a draft) is lost if it has to pass here first: where the browser
  // knows how, it goes straight to the bridge.
  if (event.addRoutes) event.waitUntil(event.addRoutes({ condition: { requestMethod: "POST" }, source: "network" }).catch(() => {}));
});
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (event) => {
  if (event.request.mode !== "navigate") return;
  // Offline: one plain line instead of the browser's error page. Nothing is cached.
  event.respondWith(
    fetch(event.request).catch(
      () => new Response("The bridge does not answer.", { status: 503, headers: { "Content-Type": "text/plain; charset=utf-8" } }),
    ),
  );
});
// Where a notification leads: a page of this side of the bridge, whatever the message says.
const inside = (address) => {
  try {
    const url = new URL(address, self.location.origin);
    if (url.origin === self.location.origin && url.pathname.startsWith(HOME)) return url.pathname + url.search;
  } catch (_) { /* no address */ }
  return HOME;
};
// A message of the bridge, in the form Safari shows by itself (push.py). It is always shown, also when a page is open:
// a browser takes the subscription back from who receives a push and shows nothing.
self.addEventListener("push", (event) => {
  let said = {};
  try { said = (event.data && event.data.json().notification) || {}; } catch (_) { /* a message that is not ours says nothing */ }
  event.waitUntil(
    self.registration.showNotification(String(said.title || "Lantern Bridge"), {
      body: String(said.body || ""), lang: typeof said.lang === "string" ? said.lang : undefined,
      tag: typeof said.tag === "string" ? said.tag : undefined, icon: `${HOME}static/icon-192.png`, data: { url: inside(said.navigate) },
    }),
  );
});
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = inside(event.notification.data && event.notification.data.url);
  event.waitUntil(
    self.clients.matchAll({ type: "window" }).then(async (all) => {
      for (const client of all) {
        try { await client.navigate(target); return await client.focus(); } catch (_) { /* a page that cannot be led there */ }
      }
      return self.clients.openWindow(target);
    }),
  );
});
