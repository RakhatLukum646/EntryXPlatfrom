import { authenticatedFetch, basicToken } from './network.js';
import { installPullToRefresh } from './pull-to-refresh.js';

const originalFetch = window.fetch.bind(window);
const form = document.getElementById('login-form');
const error = document.getElementById('error');
const submit = document.getElementById('submit');
const pageOrigin = location.origin;

form.addEventListener('submit', async event => {
  event.preventDefault();
  error.textContent = '';
  submit.disabled = true;
  try {
    const configResponse = await originalFetch('./config.json');
    const { apiOrigin } = await configResponse.json();
    const token = basicToken(form.username.value.trim(), form.password.value);
    const apiFetch = authenticatedFetch(originalFetch, pageOrigin, apiOrigin, token);
    const response = await apiFetch('/health');
    if (response.status === 401) throw new Error('Неверный логин или пароль.');
    if (!response.ok) throw new Error(`Сервер временно недоступен (${response.status}).`);
    const health = await response.json();
    if (!health.ok) throw new Error('Сервер не готов к работе.');
    const templateResponse = await originalFetch('./entryx.html');
    if (!templateResponse.ok) throw new Error('Не удалось загрузить интерфейс приложения.');
    const html = await templateResponse.text();
    const parsed = new DOMParser().parseFromString(html, 'text/html');
    const scripts = [...parsed.querySelectorAll('script')].map(script => ({ src: script.getAttribute('src'), text: script.textContent }));
    parsed.querySelectorAll('script').forEach(script => script.remove());
    form.password.value = '';
    // The authorization value remains in this closure only, never in storage or the APK.
    window.fetch = apiFetch;
    document.title = parsed.title || 'EntryX';
    document.head.querySelectorAll('style').forEach(style => style.remove());
    for (const style of parsed.head.querySelectorAll('link[rel="stylesheet"],style')) document.head.appendChild(style.cloneNode(true));
    const mobileStyle = document.createElement('style');
    mobileStyle.textContent = 'body{padding-top:env(safe-area-inset-top);padding-bottom:env(safe-area-inset-bottom)}';
    document.head.appendChild(mobileStyle);
    document.body.innerHTML = parsed.body.innerHTML;
    for (const source of scripts) {
      const script = document.createElement('script');
      if (source.src) script.src = source.src; else script.textContent = source.text;
      document.body.appendChild(script);
    }
    installPullToRefresh({
      canRefresh: () => window.entryxMobileCanRefresh?.() === true,
      refresh: () => window.entryxMobileRefresh()
    });
  } catch (problem) {
    error.textContent = problem instanceof TypeError ? 'Не удалось подключиться. Проверьте интернет и повторите вход.' : problem.message;
    submit.disabled = false;
  }
});
