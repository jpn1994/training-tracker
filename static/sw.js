// Only for notifications. Pages are never cached: the data lives on the server.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("push", e => {
  let m = {};
  try { m = e.data.json(); } catch {}
  // iOS withdraws permission from apps that receive a push without showing something.
  e.waitUntil(self.registration.showNotification(m.title || "Training", {
    body: m.body || "", tag: m.tag || "training", icon: "/icon-192.png", data: { tab: m.tab || "today" } }));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  const tab = (e.notification.data || {}).tab || "today";
  e.waitUntil((async () => {
    const open = (await self.clients.matchAll({ type: "window", includeUncontrolled: true }))[0];
    if (!open) return self.clients.openWindow("/#" + tab);
    open.postMessage({ tab });
    return open.focus();
  })());
});
