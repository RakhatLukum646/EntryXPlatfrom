# EntryX web push

The browser subscribes from the bell tab. Push is generated only when the backend inserts
a new process notification event: a task, problem, hold, cancellation or postponement.
The event insert atomically records an outbox entry in `bridge.db`; after commit the backend
wakes the delivery worker. No inbox polling or time-based push reminders are performed.
Existing history and events preceding a subscription are not sent. Role changes replace
the subscription role. Closing the tab does not unregister it. Disabling push does.

## Build and enable

1. Put Firebase Web configuration JSON in `.secrets/firebase-web.json` at repository root.
2. In this directory run `npm ci && npm run build`.
3. Put the service-account JSON outside the Docker build context, for example
   `.secrets/firebase-admin.json`; never include it in web assets or an APK.
4. Mount that file read-only at `/run/secrets/firebase-admin.json` in Bridge.
5. Set `FIREBASE_VAPID_KEY` to the project's public Web Push certificate key and
   `BRIDGE_PUBLIC_URL` to its external HTTPS origin.
6. Install `bridge/push-requirements.txt` alongside the normal bridge requirements.
7. Run `python tools/enable_web_push.py /path/to/resolved/checkout`, then rebuild Bridge.
8. Allow public access to `/firebase-messaging-sw.js` in the reverse proxy (the worker
   contains public Firebase configuration only). Keep the application and APIs protected.

Device tokens and deduplication/outbox data are stored in `bridge/data/push.db`, with
SQLite WAL files if present. Back up the whole `bridge/data` directory, alongside documents.
The event outbox in `bridge.db` is also included in this backup. Pending committed events
recover on startup; per-device deduplication prevents replay during outbox recovery.
Firebase private keys belong in the private settings backup only.

Lock-screen push content is generic; names, task descriptions and documents are fetched
after opening EntryX. Clicking a push opens the bell tab for its role. Delivery is handled
in a separate worker, without blocking CRM transitions. Invalid tokens are removed and
temporary failures retry at their scheduled deadline with bounded backoff. When no work is
pending the worker sleeps indefinitely until a newly committed event or explicit test wakes it.
Successful sends log `Push accepted by FCM` with event and role, never the device token.

Visible app windows use the cookie-authenticated, same-origin `/api/realtime` WebSocket.
Events update the bell/tasks; no incoming toast is shown in the matching deal chat or agent chat.
Only a visible window's event ACK suppresses Firebase for that installation and role; other
phones still receive their own push. Hidden tabs close their socket. Missing ACKs or broken
connections fall back to Firebase. Heartbeats track connection liveness only, never poll the inbox.
Realtime works without granting browser push permission. Firebase remains responsible for
notifications when the app is hidden or closed. The current bridge runs one Uvicorn process;
multiple workers would require a shared broker for socket routing.

The shared client also installs `document-viewer.js`, independently of push permission.
Same-origin attachment links open above the chat with close/download controls. Images, PDF,
sandboxed HTML and small text files can be previewed; other formats offer download. Closing,
Escape or browser Back preserves the underlying chat and draft. Object URLs and in-flight
requests are released on close. Rebuild with `npm run build` to publish frontend changes.

Web push requires browser support, HTTPS and user permission. Existing Android APKs use
their bundled frontend and do not gain native push from this web-only integration.
On iOS/iPadOS 16.4 or newer, add the website to Home Screen and enable push from that
standalone web app. The deployment helper adds the manifest link required for this mode.
