import { initializeApp } from 'firebase/app';
import { getMessaging } from 'firebase/messaging/sw';

// Register before Firebase's click handler to focus the existing EntryX tab without losing drafts.
self.addEventListener('notificationclick', event => {
  const message = event.notification.data?.FCM_MSG;
  if (!message) return;
  event.stopImmediatePropagation();
  event.notification.close();
  event.waitUntil((async () => {
    const url = new URL(message.data?.url || '/app#notif', self.location.origin);
    if (url.origin !== self.location.origin || url.pathname !== '/app') return;
    const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const existing = windows.find(client => new URL(client.url).origin === url.origin && new URL(client.url).pathname === '/app');
    if (existing) {
      await existing.focus();
      existing.postMessage({ type: 'entryx-push-open', payload: message.data || {} });
    } else await self.clients.openWindow(url.href);
  })());
});
const app = initializeApp(__FIREBASE_CONFIG__);
// Notification payloads are displayed by the Firebase SDK in the background, once.
getMessaging(app);
