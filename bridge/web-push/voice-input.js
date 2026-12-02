/** Browser recordings are converted to a portable PCM WAV before Dify STT. */
export function encodeWav(buffer) {
  if (!buffer.length || buffer.duration > 121) throw Error('Длительность записи — не больше 2 минут.');
  const rate = 16000, length = Math.min(120 * rate, Math.floor(buffer.duration * rate));
  const bytes = new ArrayBuffer(44 + length * 2), view = new DataView(bytes);
  const word = (offset, text) => [...text].forEach((c, i) => view.setUint8(offset + i, c.charCodeAt(0)));
  word(0, 'RIFF'); view.setUint32(4, 36 + length * 2, true); word(8, 'WAVE'); word(12, 'fmt ');
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true);
  view.setUint16(34, 16, true); word(36, 'data'); view.setUint32(40, length * 2, true);
  const channels = Array.from({ length: buffer.numberOfChannels }, (_, i) => buffer.getChannelData(i));
  for (let i = 0; i < length; i++) {
    // Average samples across each output interval to downsample and mix channels.
    const start = Math.floor(i * buffer.sampleRate / rate);
    const end = Math.min(buffer.length, Math.max(start + 1, Math.floor((i + 1) * buffer.sampleRate / rate)));
    let sample = 0;
    for (const channel of channels) for (let j = start; j < end; j++) sample += channel[j];
    sample = Math.max(-1, Math.min(1, sample / ((end - start) * channels.length)));
    view.setInt16(44 + i * 2, Math.round(sample * (sample < 0 ? 32768 : 32767)), true);
  }
  return new Blob([bytes], { type: 'audio/wav' });
}

export function installVoiceInput() {
  if (window.__entryxVoiceInstalled) return;
  window.__entryxVoiceInstalled = true;
  const style = document.createElement('style');
  style.textContent = `
    .voice-dialog{padding:0;border:0;border-radius:20px;width:min(480px,calc(100% - 24px));max-height:90vh;max-height:90dvh;color:#17191d;background:#fff;font:15px/1.5 system-ui}
    .voice-dialog::backdrop{background:#11182780}.voice-head{display:flex;align-items:center;gap:12px;padding:16px 20px;border-bottom:1px solid #e8ebf0}.voice-head h2{font-size:18px;flex:1;margin:0}
    .voice-close{display:grid;place-items:center;flex:none;width:44px;height:44px;padding:0;border:0;border-radius:50%;background:#f1f3f6;color:#17191d;font:30px/1 system-ui;cursor:pointer}
    .voice-body{padding:20px;overflow:auto}.voice-body p{margin:0 0 16px}.voice-muted{font-size:13px;color:#626b7a}.voice-timer{display:block;font-size:40px;font-variant-numeric:tabular-nums;text-align:center;padding:16px}.voice-recording{color:#bd3030}
    .voice-action{display:block;width:100%;min-height:48px;padding:12px 16px;margin:12px 0 0;border:0;border-radius:12px;background:#2457d6;color:#fff;font:600 15px system-ui;text-align:center;cursor:pointer}.voice-action:disabled{opacity:.5}.voice-action.stop{background:#bd3030}
    .voice-body textarea{box-sizing:border-box;width:100%;min-height:150px;padding:12px;border:1px solid #ccd2dd;border-radius:12px;resize:vertical;font:16px/1.5 system-ui;color:#17191d;background:#fff}.voice-body label{display:block;margin-bottom:8px;font-weight:600}.voice-error{color:#a52b29}
    @media(max-width:560px){.voice-dialog{border-radius:18px}.voice-body{padding-bottom:calc(20px + env(safe-area-inset-bottom))}}
  `;
  document.head.append(style);
  const dialog = document.createElement('dialog'); dialog.className = 'voice-dialog';
  dialog.setAttribute('aria-labelledby', 'voice-title');
  dialog.innerHTML = '<header class="voice-head"><h2 id="voice-title">Голосовой ввод</h2><button type="button" class="voice-close" aria-label="Отменить голосовой ввод">×</button></header><div class="voice-body"></div>';
  document.body.append(dialog);
  const body = dialog.querySelector('.voice-body');
  let sequence = 0, context, stream, recorder, timer, controller, audioContext, recording = false, elapsed = 0;
  const sameContext = () => typeof S === 'object' && context && S.agent === context.agent && S.scr === context.screen && S.pid === context.pid;
  function releaseMicrophone() {
    clearInterval(timer); timer = null;
    if (recorder && recorder.state !== 'inactive') recorder.stop();
    stream?.getTracks().forEach(track => track.stop()); stream = null; recording = false;
  }
  function close() {
    sequence++; controller?.abort(); releaseMicrophone();
    if (audioContext) { void audioContext.close().catch(() => {}); audioContext = null; }
    dialog.close();
  }
  function fail(message, retry) {
    body.replaceChildren();
    const p = document.createElement('p'); p.className = 'voice-error'; p.setAttribute('role', 'alert'); p.textContent = message;
    body.append(p);
    if (retry) {
      const again = document.createElement('button'); again.type = 'button'; again.className = 'voice-action'; again.textContent = 'Повторить распознавание'; again.onclick = retry; body.append(again);
    }
    const button = document.createElement('button'); button.type = 'button'; button.className = 'voice-action'; button.textContent = 'Записать заново'; button.onclick = ready;
    body.append(button);
  }
  function ready() {
    body.innerHTML = '<p>Запишите вопрос агенту. После распознавания можно проверить и исправить текст.</p><p class="voice-muted">До 2 минут. Запись отправляется на распознавание после остановки. Аудио в CRM не сохраняется.</p><button class="voice-action" type="button" data-record>Начать запись</button>';
    body.querySelector('[data-record]').onclick = () => { void start(); };
  }
  async function transcribe(blob, current) {
    if (current !== sequence || !dialog.open || !sameContext()) return;
    body.innerHTML = '<p role="status">Распознаём речь…</p><p class="voice-muted">Можно закрыть окно, чтобы отменить.</p>';
    try {
      const Audio = window.AudioContext || window.webkitAudioContext;
      const decoder = new Audio(); audioContext = decoder;
      const decoded = await decoder.decodeAudioData(await blob.arrayBuffer());
      if (current !== sequence || !sameContext()) return;
      const wav = encodeWav(decoded);
      await decoder.close(); if (audioContext === decoder) audioContext = null;
      if (current !== sequence || !sameContext()) return;
      controller = new AbortController();
      const response = await fetch('/api/audio-to-text?agent=' + encodeURIComponent(context.agent) + '&scope=' + encodeURIComponent(context.key === 'a' ? '' : context.key.slice(0, 8)),
        { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: wav, signal: controller.signal });
      const result = await response.json();
      if (current !== sequence || !dialog.open || !sameContext()) return;
      if (!response.ok) throw Error(result.detail || 'Не удалось распознать запись.');
      if (typeof result.text !== 'string' || !result.text.trim()) throw Error('Речь не распознана. Попробуйте ещё раз.');
      body.innerHTML = '<label for="voice-text">Проверьте текст</label><textarea id="voice-text" maxlength="12000"></textarea><p class="voice-muted">Проверьте суммы, даты и названия. Текст добавится к вашему черновику; отправка — обычной кнопкой чата.</p><button class="voice-action" type="button" data-apply>Вставить в сообщение</button>';
      const input = body.querySelector('textarea'); input.value = result.text.trim();
      body.querySelector('[data-apply]').onclick = () => {
        const text = input.value.trim(); if (!text || !sameContext()) return;
        const key = context.key;
        S.draft[key] = [S.draft[key] || '', text].filter(Boolean).join(' ');
        close(); if (typeof renderPhone === 'function') renderPhone();
        const field = document.getElementById('in-' + key); field?.focus();
      };
    } catch (error) {
      if (current === sequence && dialog.open && error.name !== 'AbortError') fail(error.message || 'Не удалось прочитать запись.', () => { void transcribe(blob, ++sequence); });
    } finally {
      if (audioContext && current === sequence) { void audioContext.close().catch(() => {}); audioContext = null; }
    }
  }
  async function start() {
    if (!sameContext()) return close();
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !window.MediaRecorder || !(window.AudioContext || window.webkitAudioContext)) {
      fail('Запись недоступна в этом браузере. Откройте приложение по HTTPS и разрешите доступ к микрофону.'); return;
    }
    const current = ++sequence;
    body.innerHTML = '<p role="status">Разрешите доступ к микрофону…</p>';
    try {
      const acquired = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true }, video: false });
      if (current !== sequence || !dialog.open || !sameContext()) { acquired.getTracks().forEach(track => track.stop()); return; }
      stream = acquired;
      const type = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm'].find(t => MediaRecorder.isTypeSupported(t));
      recorder = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
      const chunks = []; let bytes = 0;
      recorder.ondataavailable = event => {
        if (event.data.size) { bytes += event.data.size; chunks.push(event.data); }
        if (bytes > 8 * 1024 * 1024 && current === sequence) { sequence++; releaseMicrophone(); fail('Запись слишком большая. Попробуйте более короткое сообщение.'); }
      };
      recorder.onerror = () => { if (current === sequence) { sequence++; releaseMicrophone(); fail('Не удалось записать звук. Попробуйте ещё раз.'); } };
      recorder.onstop = () => {
        if (current !== sequence) return;
        releaseMicrophone();
        if (current === sequence && dialog.open) void transcribe(new Blob(chunks, { type: recorder.mimeType }), current);
      };
      elapsed = 0; recording = true; recorder.start(250);
      body.innerHTML = '<p class="voice-muted">Идёт запись · максимум 2 минуты</p><output class="voice-timer voice-recording" aria-label="Длительность записи">0:00</output><button class="voice-action stop" type="button" data-stop>Остановить и распознать</button>';
      body.querySelector('[data-stop]').onclick = releaseMicrophone;
      const started = Date.now();
      timer = setInterval(() => {
        elapsed = Math.floor((Date.now() - started) / 1000);
        const output = body.querySelector('output'); if (output) output.textContent = Math.floor(elapsed / 60) + ':' + String(elapsed % 60).padStart(2, '0');
        if (elapsed >= 120) releaseMicrophone();
      }, 250);
    } catch (error) {
      if (current !== sequence) return;
      releaseMicrophone();
      if (current === sequence && dialog.open) fail(error.name === 'NotAllowedError' ? 'Доступ к микрофону запрещён. Разрешите его в настройках браузера.' : 'Микрофон недоступен. Проверьте подключение и попробуйте ещё раз.');
    }
  }
  dialog.querySelector('.voice-close').onclick = close;
  dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden && dialog.open) close(); });
  window.addEventListener('pagehide', close);
  new MutationObserver(() => { if (dialog.open && !sameContext()) close(); }).observe(document.getElementById('screen') || document.body, { childList: true, subtree: true });
  document.addEventListener('click', event => {
    const button = event.target instanceof Element ? event.target.closest('[data-voice]') : null;
    if (!button) return;
    event.preventDefault(); event.stopPropagation();
    if (dialog.open || typeof S !== 'object' || S.busy) return;
    context = { agent: S.agent, screen: S.scr, pid: S.pid, key: button.dataset.voice };
    ready(); dialog.showModal();
  }, true);
}
