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

/** Record in the composer itself; recognized text joins the draft without sending it. */
export function installVoiceInput() {
  if (window.__entryxVoiceInstalled) return;
  window.__entryxVoiceInstalled = true;
  const style = document.createElement('style');
  style.textContent = `
    .comp.voice-active .cin,.comp.voice-active [data-attach]{display:none}
    .voice-panel{display:flex;align-items:center;gap:8px;flex:1;min-width:0;min-height:46px;padding:4px 6px 4px 14px;border:1px solid var(--line,#dadce0);border-radius:23px;background:var(--card2,#f7f7f5)}
    .voice-status{flex:1;min-width:0;font-size:14px;line-height:1.35;color:var(--mut,#626b7a);overflow-wrap:anywhere}
    .voice-panel.recording .voice-status{color:#b92f35;font-variant-numeric:tabular-nums}
    .voice-panel.recording::before{content:'';width:8px;height:8px;border-radius:50%;flex:none;background:#c8373d;animation:voice-pulse 1s ease-in-out infinite}
    .voice-panel.error .voice-status{color:#a52b29;font-size:13px}
    .voice-cancel,.voice-retry{display:grid;place-items:center;flex:none;min-width:40px;min-height:40px;padding:0;border:0;background:none;color:var(--ink,#17191d);font:25px/1 system-ui;cursor:pointer;border-radius:50%}
    .voice-retry{color:var(--blue,#2457d6)}
    .voice-retry[hidden]{display:none}
    [data-voice][data-voice-view=recording]{background:#fff0f0;color:#b92f35;border-color:#edc6c8}
    [data-voice]:disabled{opacity:.6}
    @keyframes voice-pulse{50%{opacity:.35}}
    @media(prefers-reduced-motion:reduce){.voice-panel.recording::before{animation:none}}
  `;
  document.head.append(style);
  let phase = 'idle', sequence = 0, context, stream, recorder, timer, controller, decoder, lastBlob, message = '', elapsed = 0;
  const host = document.getElementById('screen') || document.body;
  const sameContext = () => typeof S === 'object' && context && S.agent === context.agent && S.scr === context.screen && S.pid === context.pid;
  const icon = stop => stop
    ? '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>'
    : '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><rect x="9" y="3" width="6" height="12" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M8 22h8"/></svg>';

  function render() {
    observer.disconnect();
    for (const button of host.querySelectorAll('[data-voice]')) {
      const comp = button.closest('.comp'), active = phase !== 'idle' && sameContext() && button.dataset.voice === context.key;
      if (!comp) continue;
      comp.classList.toggle('voice-active', active);
      const view = active ? phase : 'idle';
      if (button.dataset.voiceView !== view) {
        button.dataset.voiceView = view; button.innerHTML = icon(view === 'recording');
        button.setAttribute('aria-label', view === 'recording' ? 'Остановить запись и распознать' : 'Записать голосовое сообщение');
        button.setAttribute('aria-pressed', String(view === 'recording'));
      }
      button.disabled = (typeof S === 'object' && S.busy) || (active && ['requesting', 'processing'].includes(phase));
      let panel = comp.querySelector('.voice-panel');
      if (!active) { panel?.remove(); continue; }
      if (!panel) {
        panel = document.createElement('div'); panel.className = 'voice-panel';
        panel.innerHTML = '<span class="voice-status" role="status"></span><button type="button" class="voice-retry" aria-label="Повторить распознавание" title="Повторить распознавание">↻</button><button type="button" class="voice-cancel" aria-label="Отменить голосовой ввод" title="Отменить">×</button>';
        panel.querySelector('.voice-cancel').onclick = cancel;
        panel.querySelector('.voice-retry').onclick = () => { if (phase === 'error' && lastBlob) void transcribe(lastBlob, ++sequence); };
        comp.querySelector('form').append(panel);
      }
      panel.className = 'voice-panel ' + phase;
      const status = panel.querySelector('.voice-status');
      const text = phase === 'recording' ? 'Запись · ' + Math.floor(elapsed / 60) + ':' + String(elapsed % 60).padStart(2, '0')
        : phase === 'requesting' ? 'Разрешите микрофон…' : phase === 'processing' ? 'Распознаём речь…' : message;
      status.setAttribute('role', phase === 'recording' ? 'timer' : 'status');
      if (status.textContent !== text) status.textContent = text;
      panel.querySelector('.voice-retry').hidden = phase !== 'error' || !lastBlob;
    }
    observer.observe(host, { childList: true, subtree: true });
  }
  function releaseMicrophone() {
    clearInterval(timer); timer = null;
    if (recorder && recorder.state !== 'inactive') recorder.stop();
    stream?.getTracks().forEach(track => track.stop()); stream = null;
  }
  function cancel() {
    sequence++; controller?.abort(); releaseMicrophone();
    if (decoder) { void decoder.close().catch(() => {}); decoder = null; }
    phase = 'idle'; context = null; lastBlob = null; message = ''; render();
  }
  function fail(text) { message = text; phase = 'error'; render(); }
  async function transcribe(blob, current) {
    if (current !== sequence || !sameContext()) return;
    phase = 'processing'; lastBlob = blob; render();
    const Audio = window.AudioContext || window.webkitAudioContext;
    let localDecoder;
    try {
      localDecoder = new Audio(); decoder = localDecoder;
      const decoded = await localDecoder.decodeAudioData(await blob.arrayBuffer());
      if (current !== sequence || !sameContext()) return;
      const wav = encodeWav(decoded);
      await localDecoder.close(); if (decoder === localDecoder) decoder = null;
      if (current !== sequence || !sameContext()) return;
      controller = new AbortController();
      const response = await fetch('/api/audio-to-text?agent=' + encodeURIComponent(context.agent) + '&scope=' + encodeURIComponent(context.key === 'a' ? '' : context.key.slice(0, 8)),
        { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: wav, signal: controller.signal });
      const result = await response.json();
      if (current !== sequence || !sameContext()) return;
      if (!response.ok) throw Error(result.detail || 'Не удалось распознать запись.');
      if (typeof result.text !== 'string' || !result.text.trim()) throw Error('Речь не распознана. Попробуйте ещё раз.');
      const key = context.key;
      S.draft[key] = [S.draft[key] || '', result.text.trim()].filter(Boolean).join(' ');
      cancel(); if (typeof renderPhone === 'function') renderPhone();
      document.getElementById('in-' + key)?.focus();
    } catch (error) {
      if (current === sequence && error.name !== 'AbortError') fail(error.message || 'Не удалось прочитать запись.');
    } finally {
      if (localDecoder && decoder === localDecoder) { void localDecoder.close().catch(() => {}); decoder = null; }
    }
  }
  async function start() {
    if (!sameContext()) return cancel();
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !window.MediaRecorder || !(window.AudioContext || window.webkitAudioContext)) {
      fail('Запись недоступна. Откройте приложение по HTTPS и разрешите микрофон.'); return;
    }
    const current = ++sequence;
    lastBlob = null; phase = 'requesting'; render();
    try {
      const acquired = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true }, video: false });
      if (current !== sequence || !sameContext()) { acquired.getTracks().forEach(track => track.stop()); return; }
      stream = acquired;
      const type = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm'].find(t => MediaRecorder.isTypeSupported(t));
      recorder = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
      const chunks = []; let bytes = 0;
      recorder.ondataavailable = event => {
        if (event.data.size) { bytes += event.data.size; chunks.push(event.data); }
        if (bytes > 8 * 1024 * 1024 && current === sequence) { sequence++; releaseMicrophone(); fail('Запись слишком большая. Запишите короче.'); }
      };
      recorder.onerror = () => { if (current === sequence) { sequence++; releaseMicrophone(); fail('Не удалось записать звук. Попробуйте ещё раз.'); } };
      recorder.onstop = () => {
        if (current !== sequence) return;
        releaseMicrophone();
        void transcribe(new Blob(chunks, { type: recorder.mimeType }), current);
      };
      elapsed = 0; recorder.start(250); phase = 'recording'; render();
      const started = Date.now();
      timer = setInterval(() => {
        elapsed = Math.floor((Date.now() - started) / 1000); render();
        if (elapsed >= 120) stop();
      }, 250);
    } catch (error) {
      if (current !== sequence) return;
      releaseMicrophone();
      fail(error.name === 'NotAllowedError' ? 'Доступ к микрофону запрещён. Разрешите его в настройках браузера.' : 'Микрофон недоступен. Попробуйте ещё раз.');
    }
  }
  function stop() { if (phase === 'recording') { phase = 'processing'; render(); releaseMicrophone(); } }
  const observer = new MutationObserver(() => {
    if (phase !== 'idle' && (!sameContext() || S.busy)) cancel();
    else render();
  });
  document.addEventListener('visibilitychange', () => { if (document.hidden && phase !== 'idle') cancel(); });
  window.addEventListener('pagehide', cancel);
  document.addEventListener('click', event => {
    const button = event.target instanceof Element ? event.target.closest('[data-voice]') : null;
    if (!button) return;
    event.preventDefault(); event.stopPropagation();
    if (typeof S !== 'object' || S.busy) return;
    if (phase === 'recording') return stop();
    if (['requesting', 'processing'].includes(phase)) return;
    context = { agent: S.agent, screen: S.scr, pid: S.pid, key: button.dataset.voice };
    void start();
  }, true);
  render();
}
