import { PullGesture } from './pull-gesture.js';

export function installPullToRefresh({ canRefresh, refresh }) {
  const gesture = new PullGesture();
  let body = null, refreshing = false, timer = null;
  const style = document.createElement('style');
  style.textContent = `
    .entryx-pull{position:fixed;left:50%;z-index:1000;pointer-events:none;opacity:0;
      display:flex;align-items:center;gap:9px;padding:10px 15px;border-radius:24px;
      background:#fff;color:#2457d6;box-shadow:0 3px 18px #19233326;
      font:500 13px/1.3 system-ui,sans-serif;white-space:nowrap;max-width:95vw;
      transform:translate(-50%,-8px);transition:opacity .16s,transform .16s}
    .entryx-pull[data-visible=true]{opacity:1}
    .entryx-pull-icon{display:inline-block;font-size:20px;line-height:20px}
    .entryx-pull[data-state=loading] .entryx-pull-icon{animation:entryx-pull-spin .8s linear infinite}
    .entryx-pull[data-state=error]{color:#b42318}
    @keyframes entryx-pull-spin{to{transform:rotate(360deg)}}
    @media(prefers-reduced-motion:reduce){.entryx-pull{transition:none}.entryx-pull[data-state=loading] .entryx-pull-icon{animation:none}}
  `;
  document.head.appendChild(style);
  const indicator = document.createElement('div');
  indicator.className = 'entryx-pull';
  indicator.dataset.visible = 'false';
  indicator.setAttribute('role', 'status');
  indicator.setAttribute('aria-live', 'off');
  const icon = document.createElement('span'); icon.className = 'entryx-pull-icon'; icon.setAttribute('aria-hidden', 'true');
  const label = document.createElement('span');
  indicator.append(icon, label); document.body.appendChild(indicator);

  function hide() {
    indicator.dataset.visible = 'false';
    indicator.style.transform = 'translate(-50%,-8px)';
    indicator.setAttribute('aria-live', 'off');
  }
  function show(state, text, distance = 58) {
    indicator.dataset.state = state;
    indicator.dataset.visible = 'true';
    indicator.style.top = `${(body?.isConnected ? body : document.querySelector('#screen .body'))?.getBoundingClientRect().top ?? 70}px`;
    indicator.style.transform = `translate(-50%,${Math.max(6, distance - 40)}px)`;
    icon.textContent = state === 'done' ? '✓' : state === 'error' ? '!' : state === 'ready' ? '↑' : '↻';
    label.textContent = text;
  }
  function eligible(target) {
    if (refreshing || !canRefresh() || document.activeElement?.matches('input,textarea,select,[contenteditable=true]')) return null;
    if (!(target instanceof Element) || target.closest('input,textarea,select,[contenteditable=true],.pop,.chips')) return null;
    const candidate = target.closest('#screen .body');
    if (!candidate || candidate.scrollTop > 1) return null;
    for (let el = target; el && el !== candidate; el = el.parentElement) {
      if (el.scrollTop > 1 && el.scrollHeight > el.clientHeight) return null;
    }
    return candidate;
  }
  async function performRefresh() {
    if (refreshing) return;
    refreshing = true;
    indicator.setAttribute('aria-live', 'polite');
    show('loading', 'Обновляем…');
    const started = Date.now();
    try {
      await refresh();
      await new Promise(resolve => setTimeout(resolve, Math.max(0, 450 - (Date.now() - started))));
      show('done', 'Обновлено');
      timer = setTimeout(hide, 900);
    } catch {
      show('error', 'Не удалось обновить. Повторите жест.');
      timer = setTimeout(hide, 2400);
    } finally {
      refreshing = false;
      body = null;
    }
  }
  document.addEventListener('touchstart', event => {
    if (event.touches.length !== 1 || refreshing) { gesture.cancel(); return; }
    body = eligible(event.target);
    gesture.begin(event.touches[0].clientX, event.touches[0].clientY, !!body);
    if (body) { clearTimeout(timer); hide(); }
  }, { passive: true });
  document.addEventListener('touchmove', event => {
    if (!gesture.tracking) return;
    if (event.touches.length !== 1 || !body?.isConnected || !canRefresh()) { gesture.cancel(); hide(); return; }
    const move = gesture.move(event.touches[0].clientX, event.touches[0].clientY, body.scrollTop <= 1);
    if (!move.capture) { hide(); return; }
    if (event.cancelable) event.preventDefault();
    indicator.style.transition = 'opacity .16s';
    show(move.ready ? 'ready' : 'pull', move.ready ? 'Отпустите для обновления' : 'Потяните вниз', move.distance);
  }, { passive: false });
  document.addEventListener('touchend', () => {
    indicator.style.transition = '';
    if (gesture.end() && canRefresh()) void performRefresh();
    else if (!refreshing) { hide(); body = null; }
  }, { passive: true });
  document.addEventListener('touchcancel', () => {
    gesture.cancel();
    if (!refreshing) { hide(); body = null; }
  }, { passive: true });
}
