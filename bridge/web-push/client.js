import { initializeApp } from 'firebase/app';
import { getMessaging, getToken, deleteToken, onMessage, isSupported } from 'firebase/messaging';
import { installDocumentViewer } from './document-viewer.js';
import { installVoiceInput } from './voice-input.js';

installDocumentViewer();
installVoiceInput();

if (!window.__entryxWebPushInstalled) {
  window.__entryxWebPushInstalled = true;
  void start();
}

async function start() {
  const installationKey = 'entryx.webpush.installation';
  const enabledKey = 'entryx.webpush.enabled';
  let id = localStorage.getItem(installationKey);
  if (!id) { id = crypto.randomUUID(); localStorage.setItem(installationKey, id); }
  let messaging, registration, config, token = '', registeredAgent = '', syncing = false, busy = false;
  let state = 'loading', errorText = '';
  let socket, reconnectTimer, heartbeat, reconnectAttempt = 0, socketAgent = '', leaving = false, refreshTimer;
  const received = new Set();
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const standalone = navigator.standalone || matchMedia('(display-mode: standalone)').matches;
  const agent = () => typeof S === 'object' ? S.agent : '';
  const notifyView = () => typeof S === 'object' && S.scr === 'notif';
  const refreshInbox = () => {
    if (typeof loadMe === 'function') void loadMe();
    if (typeof loadInbox === 'function') void loadInbox();
  };
  const observer = new MutationObserver(() => { render(); void syncRole(); sendPresence(); });
  const screen = document.getElementById('screen');
  if (!screen) return;
  observer.observe(screen, { childList: true, subtree: true });

  function receiveNotification(data, transport) {
    if (document.hidden || !data?.notification_id || data.agent !== agent()) return false;
    if (received.has(data.notification_id)) return true;
    received.add(data.notification_id);
    if (received.size > 200) received.delete(received.values().next().value);
    if (!refreshTimer) refreshTimer = setTimeout(() => { refreshTimer = null; refreshInbox(); }, 100);
    const inChat = typeof S === 'object' && (S.scr === 'achat' || (['pchat', 'grp'].includes(S.scr) && S.pid === data.deal_id));
    if (!inChat && typeof toast === 'function') {
      const text = [data.title, data.body].filter(Boolean).join(' — ') || 'Новое уведомление EntryX';
      toast(text.replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c])));
    }
    window.dispatchEvent(new CustomEvent('entryx:notification', { detail: { ...data, transport } }));
    return true;
  }
  function sendPresence(force = false) {
    const current = agent();
    if (socket?.readyState !== WebSocket.OPEN || !current || (!force && current === socketAgent)) return;
    socket.send(JSON.stringify({ type: 'state', installation_id: id, agent: current, visible: !document.hidden }));
    socketAgent = current;
  }
  function disconnectRealtime() {
    clearTimeout(reconnectTimer); clearInterval(heartbeat);
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: 'state', installation_id: id, agent: agent(), visible: false }));
    }
    socket?.close(); socketAgent = '';
  }
  function connectRealtime() {
    if (leaving || document.hidden || !('WebSocket' in window)) return;
    if (socket && [WebSocket.CONNECTING, WebSocket.OPEN].includes(socket.readyState)) return;
    clearTimeout(reconnectTimer);
    const url = new URL('/api/realtime', location.href); url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const connection = socket = new WebSocket(url);
    connection.onopen = () => {
      reconnectAttempt = 0; socketAgent = ''; sendPresence(true);
      clearInterval(heartbeat); heartbeat = setInterval(() => sendPresence(true), 20000);
      refreshInbox();
    };
    connection.onmessage = event => {
      let message; try { message = JSON.parse(event.data); } catch { return; }
      if (message.type === 'notification' && receiveNotification(message.data, 'websocket')) {
        connection.send(JSON.stringify({ type: 'ack', notification_id: message.data.notification_id }));
      }
    };
    connection.onclose = event => {
      if (socket !== connection) return;
      clearInterval(heartbeat); socketAgent = '';
      if (event.code === 4401) {
        location.assign('/login?next=' + encodeURIComponent(location.pathname + location.search + location.hash));
        return;
      }
      if (!leaving && !document.hidden) {
        reconnectTimer = setTimeout(connectRealtime, Math.min(30000, 1000 * 2 ** Math.min(reconnectAttempt++, 5)) + Math.random() * 250);
      }
    };
    connection.onerror = () => connection.close();
  }
  connectRealtime();
  window.addEventListener('pagehide', () => { leaving = true; disconnectRealtime(); });
  window.addEventListener('pageshow', () => { leaving = false; connectRealtime(); });
  const style = document.createElement('style');
  style.textContent = '.web-push-settings{margin:12px 20px;padding:14px 16px;border:1px solid #e1e4e9;border-radius:14px;font-size:13px;line-height:1.45;color:#596171;display:flex;align-items:center;gap:12px;flex-wrap:wrap}.web-push-settings span{flex:1;min-width:150px}.web-push-settings button{border:0;border-radius:10px;background:#2457d6;color:white;padding:10px 12px;font:600 13px system-ui;flex:none}.web-push-settings .push-test{background:#eef2ff;color:#2457d6}.web-push-settings button:disabled{opacity:.55}';
  document.head.appendChild(style);

  function render() {
    const body = screen.querySelector('.body');
    if (!body || !notifyView()) return;
    let card = body.querySelector('.web-push-settings');
    if (!card) {
      card = document.createElement('section'); card.className = 'web-push-settings';
      card.innerHTML = '<span role="status" aria-live="polite"></span><button type="button"></button><button class="push-test" type="button">Проверить push</button>';
      card.querySelector('button').addEventListener('click', () => { void (state === 'enabled' ? disable() : enable()); });
      card.querySelector('.push-test').addEventListener('click', () => { void testPush(); });
      body.append(card);
    }
    const messages = {
      loading: 'Проверяем push-уведомления…', unavailable: 'Push пока не настроены на сервере.',
      unsupported: ios && !standalone ? 'На iPhone добавьте EntryX на экран «Домой» через меню «Поделиться», затем откройте с этой иконки и включите push.' : 'Этот браузер не поддерживает push-уведомления.',
      denied: 'Уведомления заблокированы. Разрешите их в настройках браузера.',
      disabled: 'Получайте уведомления об изменениях для выбранной роли, даже когда сайт не открыт.',
      enabled: 'Push включены для выбранной роли.', error: errorText || 'Не удалось подключить push. Попробуйте ещё раз.'
    };
    const text = messages[state]; const label = busy ? 'Подождите…' : state === 'enabled' ? 'Выключить' : 'Включить push';
    const span = card.querySelector('span'), button = card.querySelector('button');
    if (span.textContent !== text) span.textContent = text;
    if (button.textContent !== label) button.textContent = label;
    button.hidden = ['loading', 'unavailable', 'unsupported', 'denied'].includes(state);
    button.disabled = busy;
    card.querySelector('.push-test').hidden = state !== 'enabled';
    card.querySelector('.push-test').disabled = busy;
  }
  function setState(value, error = '') { state = value; errorText = error; render(); }
  async function api(path, data) {
    const response = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
    if (!response.ok) throw Error(`Push HTTP ${response.status}`);
    return response.json();
  }
  async function syncRole() {
    const current = agent();
    if (!token || !current || current === registeredAgent || syncing || localStorage.getItem(enabledKey) !== 'true') return;
    syncing = true;
    try {
      await api('/api/push/devices', { installation_id: id, token, agent: current });
      registeredAgent = current;
      setState('enabled');
    } catch { setState('error', 'Телефон не зарегистрирован на сервере. Нажмите «Включить push» ещё раз.'); }
    finally { syncing = false; }
    // If the role changed while registration was in flight, register the latest selection.
    if (registeredAgent && agent() !== registeredAgent && state === 'enabled') void syncRole();
  }
  async function enable() {
    if (busy || !messaging || !config?.enabled) return;
    busy = true; render();
    try {
      // This call happens directly from a button click when permission is not granted.
      const permission = Notification.permission === 'granted' ? 'granted' : await Notification.requestPermission();
      if (permission !== 'granted') { setState(permission === 'denied' ? 'denied' : 'disabled'); return; }
      registration = registration || await navigator.serviceWorker.register('/firebase-messaging-sw.js', { scope: '/' });
      await navigator.serviceWorker.ready;
      token = await getToken(messaging, { vapidKey: config.vapidKey, serviceWorkerRegistration: registration });
      if (!token) throw Error('No FCM token');
      localStorage.setItem(enabledKey, 'true'); registeredAgent = '';
      await syncRole();
    } catch { setState('error', 'Не удалось включить push. Проверьте интернет и разрешение уведомлений.'); }
    finally { busy = false; render(); }
  }
  async function disable() {
    if (busy) return;
    busy = true; render();
    try {
      if (token) await api('/api/push/devices/remove', { installation_id: id, token, agent: registeredAgent || agent() });
      await deleteToken(messaging);
      localStorage.setItem(enabledKey, 'false'); token = ''; registeredAgent = ''; setState('disabled');
    } catch { setState('error', 'Не удалось отключить push. Повторите попытку.'); }
    finally { busy = false; render(); }
  }
  async function testPush() {
    if (busy || !token || !registeredAgent) return;
    busy = true; render();
    try {
      await api('/api/push/test', { installation_id: id, token, agent: registeredAgent });
      if (typeof toast === 'function') toast('Тест поставлен на отправку.');
    } catch {
      if (typeof toast === 'function') toast('Не удалось отправить тест. Попробуйте через минуту.');
    } finally { busy = false; render(); }
  }
  async function openNotifications(data = {}) {
    if (typeof S !== 'object') return;
    if (data.agent && data.agent !== S.agent && S.agents.some(a => a.key === data.agent)) await pickAgent(data.agent);
    go('notif'); refreshInbox();
  }
  navigator.serviceWorker?.addEventListener('message', event => {
    if (event.data?.type === 'entryx-push-open') void openNotifications(event.data.payload);
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      connectRealtime(); sendPresence(true);
      registeredAgent = ''; void syncRole(); refreshInbox();
    } else disconnectRealtime();
  });
  try {
    if (!window.isSecureContext || !('Notification' in window) || !(await isSupported())) { setState('unsupported'); return; }
    const response = await fetch('/api/push/config');
    if (!response.ok) throw Error('Push configuration unavailable');
    config = await response.json();
    if (!config.enabled || !config.vapidKey) { setState('unavailable'); return; }
    const app = initializeApp(__FIREBASE_CONFIG__, 'entryx-web-push'); messaging = getMessaging(app);
    onMessage(messaging, payload => receiveNotification(payload.data, 'firebase'));
    setState(Notification.permission === 'denied' ? 'denied' : 'disabled');
    if (Notification.permission === 'granted' && localStorage.getItem(enabledKey) === 'true') await enable();
  } catch { setState('error', 'Не удалось проверить push. Обновите страницу и попробуйте ещё раз.'); }
}
