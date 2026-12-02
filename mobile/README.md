# EntryX Android

Capacitor app with bundled EntryX screens. Backend: https://85.202.192.44:9443.
The frontend snapshot and commit are recorded in `vendor/source.json`.
Existing repository merge conflicts are left untouched.

Version 0.1.1 adds pull-to-refresh at the top of Today and Notifications. Pull down and release
after the indicator changes to refresh tasks and notifications. Chat scrolling and drafts are preserved;
chat screens and text editing do not activate the gesture. Network errors keep the existing screen data.

## Build a test APK

Requires Node 22+, Java 21, Android SDK 36 and accepted Android SDK licenses.

```powershell
cd mobile
npm ci
npm test
npm run build
npx cap sync android
cd android
.\gradlew.bat assembleDebug
```

The installable test APK is `android/app/build/outputs/apk/debug/app-debug.apk`.
It uses Android's debug signing key; publishing requires a separate release signing configuration.

The login uses the current EntryX HTTP Basic account. Passwords are entered at runtime and retained
in memory for the session; no account passwords or backend API keys are bundled.
The backend proxy must permit CORS requests from `https://localhost`, including Authorization
and Content-Type headers. Public website login remains protected.

The app requires internet. Files can be selected using the Android file picker. Server document links
and CRM links may open in the external browser, which has its own login session.
Firebase login, push notifications and offline task changes are not included in this first build.

Override the backend origin at build time with `ENTRYX_API_URL` (HTTPS only).
Refresh `vendor/chat.html` and `vendor/app.css` from the deployed frontend before rebuilding screens.
