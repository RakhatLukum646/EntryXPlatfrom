/** Attachment preview stays above the existing chat so drafts and scroll are retained. */
export function installDocumentViewer() {
  if (window.__entryxDocumentViewerInstalled) return;
  window.__entryxDocumentViewerInstalled = true;
  const style = document.createElement('style');
  style.textContent = `
    .entryx-document{border:0;padding:0;margin:0;width:100%;max-width:none;height:100vh;height:100dvh;max-height:none;background:#f3f4f6;color:#17191d;position:fixed;inset:0}
    .entryx-document[open]{display:flex;flex-direction:column}
    .entryx-document::backdrop{background:#fff}
    .entryx-document-head{display:flex;align-items:center;gap:12px;padding:calc(8px + env(safe-area-inset-top)) max(12px,env(safe-area-inset-right)) 8px max(12px,env(safe-area-inset-left));background:#fff;border-bottom:1px solid #e3e6eb;flex:none;min-height:60px;box-sizing:border-box;font-family:system-ui,sans-serif}
    .entryx-document-title{margin:0;min-width:0;flex:1;font-size:15px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .entryx-document-download{color:#2457d6;font-size:14px;font-weight:600;text-decoration:none;padding:12px 4px;flex:none}
    .entryx-document-close{display:grid;place-items:center;flex:none;width:44px;height:44px;border:0;border-radius:50%;background:#f0f1f4;color:#17191d;font:32px/1 system-ui,sans-serif;cursor:pointer}
    .entryx-document-close:focus-visible,.entryx-document-download:focus-visible{outline:3px solid #2457d6;outline-offset:2px}
    .entryx-document-content{flex:1;min-height:0;overflow:auto;position:relative;display:flex;align-items:center;justify-content:center;padding-bottom:env(safe-area-inset-bottom);box-sizing:border-box}
    .entryx-document-content iframe{border:0;width:100%;height:100%;background:#fff}
    .entryx-document-content img{display:block;max-width:100%;max-height:100%;object-fit:contain}
    .entryx-document-content pre{align-self:stretch;width:100%;margin:0;padding:20px;box-sizing:border-box;background:#fff;white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.6 ui-monospace,monospace}
    .entryx-document-status{max-width:340px;padding:28px;text-align:center;line-height:1.6;font:15px/1.6 system-ui,sans-serif;color:#606775}
    @media(max-width:420px){.entryx-document-head{gap:8px}.entryx-document-title{font-size:14px}}
  `;
  document.head.appendChild(style);
  const dialog = document.createElement('dialog');
  dialog.className = 'entryx-document';
  dialog.setAttribute('aria-labelledby', 'entryx-document-title');
  dialog.innerHTML = `<header class="entryx-document-head"><h2 class="entryx-document-title" id="entryx-document-title"></h2><a class="entryx-document-download" download>Скачать</a><button class="entryx-document-close" type="button" aria-label="Закрыть документ и вернуться в чат" title="Вернуться в чат">×</button></header><div class="entryx-document-content"></div>`;
  document.body.appendChild(dialog);
  const title = dialog.querySelector('h2');
  const download = dialog.querySelector('a');
  const closeButton = dialog.querySelector('button');
  const content = dialog.querySelector('.entryx-document-content');
  let controller, objectUrl, historyKey, previousFocus, sequence = 0;

  function status(text) {
    const element = document.createElement('p'); element.className = 'entryx-document-status'; element.textContent = text;
    content.replaceChildren(element);
  }
  function clearFile() {
    controller?.abort(); controller = null;
    content.replaceChildren();
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = null;
  }
  function close(changeHistory = true) {
    if (!dialog.open) return;
    const ownedHistory = history.state?.entryxDocumentPreview === historyKey;
    historyKey = null; sequence++;
    clearFile(); dialog.close();
    if (previousFocus?.isConnected) previousFocus.focus({ preventScroll: true });
    if (changeHistory && ownedHistory) history.back();
  }
  closeButton.addEventListener('click', () => close());
  dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
  document.addEventListener('keydown', event => {
    if (dialog.open && event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
  }, true);
  window.addEventListener('popstate', () => {
    if (dialog.open && history.state?.entryxDocumentPreview !== historyKey) close(false);
  });
  window.addEventListener('pagehide', () => close(false));

  function fileName(response, fallback) {
    const header = response.headers.get('content-disposition') || '';
    const encoded = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header);
    if (encoded) { try { return decodeURIComponent(encoded[1].trim()); } catch { /* use fallback */ } }
    return /filename\s*=\s*"([^"]+)"/i.exec(header)?.[1] || fallback;
  }
  async function open(url, name) {
    if (!dialog.open) {
      previousFocus = document.activeElement;
      historyKey = crypto.randomUUID();
      history.pushState({ ...history.state, entryxDocumentPreview: historyKey }, '', location.href);
      dialog.showModal();
    }
    clearFile();
    const current = ++sequence;
    controller = new AbortController();
    title.textContent = name; download.href = url.href; download.download = name;
    status('Открываем документ…'); closeButton.focus({ preventScroll: true });
    try {
      const response = await fetch(url.href, { signal: controller.signal });
      if (!response.ok) throw Error('File unavailable');
      const nameFromHeader = fileName(response, name);
      const blob = await response.blob();
      if (!dialog.open || current !== sequence) return;
      title.textContent = nameFromHeader; download.download = nameFromHeader;
      const type = blob.type.split(';')[0].toLowerCase();
      if (type === 'application/pdf' || nameFromHeader.toLowerCase().endsWith('.pdf')) {
        const signature = await blob.slice(0, 5).text();
        if (!dialog.open || current !== sequence) return;
        if (signature !== '%PDF-') { status('Не удалось показать PDF. Попробуйте скачать файл.'); return; }
        objectUrl = URL.createObjectURL(new Blob([blob], { type: 'application/pdf' }));
        const frame = document.createElement('iframe'); frame.title = nameFromHeader; frame.src = objectUrl;
        frame.addEventListener('load', () => { if (dialog.open && current === sequence) closeButton.focus({ preventScroll: true }); });
        content.replaceChildren(frame);
      } else if (type === 'text/html') {
        objectUrl = URL.createObjectURL(blob);
        const frame = document.createElement('iframe'); frame.title = nameFromHeader;
        frame.setAttribute('sandbox', ''); frame.setAttribute('referrerpolicy', 'no-referrer'); frame.src = objectUrl;
        frame.addEventListener('load', () => { if (dialog.open && current === sequence) closeButton.focus({ preventScroll: true }); });
        content.replaceChildren(frame);
      } else if (type.startsWith('image/')) {
        objectUrl = URL.createObjectURL(blob);
        const image = document.createElement('img'); image.alt = nameFromHeader; image.src = objectUrl;
        image.onerror = () => { if (current === sequence) status('Не удалось показать изображение. Попробуйте скачать файл.'); };
        content.replaceChildren(image);
      } else if ((type.startsWith('text/') || ['application/json', 'application/xml'].includes(type)) && blob.size <= 1024 * 1024) {
        const text = await blob.text();
        if (!dialog.open || current !== sequence) return;
        const pre = document.createElement('pre'); pre.textContent = text; content.replaceChildren(pre);
      } else {
        status('Этот формат можно открыть после скачивания. Нажмите «Скачать» вверху.');
      }
    } catch (error) {
      if (error.name !== 'AbortError' && dialog.open && current === sequence) status('Не удалось открыть файл. Проверьте соединение и попробуйте ещё раз.');
    }
  }

  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target instanceof Element ? event.target.closest('a[href]') : null;
    if (!link || dialog.contains(link) || link.hasAttribute('download')) return;
    let url; try { url = new URL(link.href, location.href); } catch { return; }
    if (url.origin !== location.origin || !/^\/files\/[^/]+\/?$/.test(url.pathname)) return;
    event.preventDefault(); event.stopPropagation();
    const name = link.querySelector('.doc-n')?.textContent || link.textContent.trim() || 'Документ';
    void open(url, name);
  }, true);
}
