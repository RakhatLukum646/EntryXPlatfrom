/* Просмотр любого файла из карточек: PDF и картинки внутри приложения, сверху «Поделиться», «Скачать», «Закрыть».
   Перехватывает ссылки /files/<id> (и кнопки с data-go="/files/…"), остальной код страниц не трогает. */
(() => {
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const style = document.createElement("style");
  style.textContent = `.fv{position:fixed;inset:0;z-index:2147483000;background:#f4f4f1;display:flex;flex-direction:column;font:15px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;color:#111}
.fv-name{padding:12px 16px;padding-top:max(12px,env(safe-area-inset-top));background:#fff;border-bottom:1px solid #e3e3df;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fv-bar{display:flex;flex:none;gap:8px;padding:10px 12px;padding-bottom:max(10px,env(safe-area-inset-bottom));background:white;border-top:1px solid #e3e3df}
.fv-bar button{flex:1;min-width:0;min-height:48px;display:flex;align-items:center;justify-content:center;gap:6px;padding:6px 2px;border-radius:14px;border:1px solid #d7dae1;background:white;color:#16181d;font:600 15px/1.25 system-ui;cursor:pointer}
.fv-bar [data-fv=save]{background:#2457d6;border-color:#2457d6;color:white}
.fv-bar button[hidden]{display:none}
.fv-bar button:disabled{opacity:.5;cursor:default}
@media(max-width:480px){.fv-bar button{flex-direction:column;font-size:12px;gap:4px;min-height:56px}.fv-bar{gap:6px;padding-inline:8px}}
.fv-body{flex:1;min-height:0;display:flex;align-items:center;justify-content:center;overflow:auto}
.fv-body iframe{width:100%;height:100%;border:0;background:#fff}
.fv-body img{max-width:100%;max-height:100%;object-fit:contain}
.fv-note{max-width:320px;text-align:center;color:#666;padding:24px}
.fv-toast{position:absolute;left:50%;bottom:calc(90px + env(safe-area-inset-bottom));transform:translateX(-50%);background:#111;color:#fff;border-radius:18px;padding:8px 16px;font-size:14px}
`;
  style.textContent += `.fv-excel{flex:1;align-self:stretch;min-height:0;min-width:0;overflow:auto;background:#fff;padding:12px}
.fv-excel select{max-width:100%;font:inherit;margin-bottom:10px}.fv-excel table{border-collapse:collapse;font-size:13px}
.fv-excel td,.fv-excel th{padding:5px 9px;border:1px solid #ddd;min-width:50px;max-width:440px;overflow-wrap:anywhere}.fv-excel th{background:#f3f3f0;color:#666}.fv-excel p{font-size:13px;color:#666}
.fv-word{flex:1;align-self:stretch;max-width:820px;min-width:0;overflow:auto;padding:16px;background:white;overflow-wrap:anywhere}.fv-word p{white-space:pre-wrap}.fv-word table{border-collapse:collapse}.fv-word td{padding:5px 8px;border:1px solid #ddd}`;
  document.head.appendChild(style);

  let open = null;
  const close = () => { if (!open) return; URL.revokeObjectURL(open.url || ""); open.root.remove(); open = null; document.removeEventListener("keydown", onKey, true); };
  const onKey = e => { if (e.key === "Escape") { e.preventDefault(); close(); } };
  const toast = (root, text) => { const t = document.createElement("div"); t.className = "fv-toast"; t.textContent = text; root.appendChild(t); setTimeout(() => t.remove(), 2200); };
  const controls = [
    ['close', 'Закрыть', 'M6 6l12 12M18 6 6 18', ''],
    ['share', 'Поделиться', 'M12 15V4M8 8l4-4 4 4M6 12H5v8h14v-8h-1', 'hidden'],
    ['save', 'Скачать', 'M12 4v12m-4-4 4 4 4-4M5 17v3h14v-3', 'disabled']
  ];
  const button = ([key, label, path, state]) => `<button type="button" data-fv="${key}" aria-label="${label}" title="${label}" ${state}><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg><span>${label}</span></button>`;
  const nameOf = (res, fallback) => {
    const h = res.headers.get("content-disposition") || "";
    const star = /filename\*=UTF-8''([^;]+)/i.exec(h), plain = /filename="?([^";]+)"?/i.exec(h);
    try { if (star) return decodeURIComponent(star[1]); } catch (e) { /* имя не раскодировалось */ }
    return plain ? plain[1] : fallback;
  };

  async function previewData(href, mode, local) {
    const preview = new URL(href || location.href, location.href);
    preview.searchParams.set("preview", mode);
    const response = local ? await local(mode) : await fetch(preview, {credentials:"same-origin"});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Не удалось открыть документ");
    return data;
  }

  async function showExcel(body, href, local) {
    body.innerHTML = '<div class="fv-note">Открываю таблицу…</div>';
    try {
      const data = await previewData(href, "excel", local);
      body.innerHTML = '<div class="fv-excel"><select aria-label="Лист Excel"></select><div></div></div>';
      const select = body.querySelector("select"), panel = select.nextElementSibling;
      select.replaceChildren(...data.sheets.map((sheet, index) => new Option(sheet.name, index)));
      select.onchange = () => {
        const sheet = data.sheets[Number(select.value)];
        panel.innerHTML = (data.limited ? '<p>Предпросмотр до 10 листов, по 150 строк и 24 столбца. Полная таблица доступна при скачивании.</p>' : '') +
          (sheet?.rows.length ? '<table aria-label="' + esc(sheet.name) + '"><tbody>' +
            sheet.rows.map((row, i) => '<tr><th scope="row">' + (i+1) + '</th>' +
              row.map(cell => '<td>' + esc(cell) + '</td>').join('') + '</tr>').join('') +
            '</tbody></table>' : '<p>Лист пуст.</p>');
      };
      select.onchange();
    } catch (error) {
      body.innerHTML = '<div class="fv-note">' + esc(error.message) + '</div>';
    }
  }

  async function showWord(body, href, local) {
    try {
      const data = await previewData(href, "word", local);
      const content = data.blocks.map(block => block.rows
        ? '<table><tbody>' + block.rows.map(row => '<tr>' + row.map(cell => '<td>' + esc(cell) + '</td>').join('') + '</tr>').join('') + '</tbody></table>'
        : '<p>' + esc(block.text) + '</p>').join('');
      body.innerHTML = '<div class="fv-word">' + (data.limited ? '<p>Показана часть документа. Полный файл доступен при скачивании.</p>' : '') + (content || '<p>В документе нет текста для просмотра.</p>') + '</div>';
    } catch (error) {
      body.innerHTML = '<div class="fv-note">' + esc(error.message) + '</div>';
    }
  }

  async function view(href, label, host = document.body, localFile, localPreview) {
    close();
    const root = document.createElement("div");
    root.className = "fv"; root.setAttribute("role", "dialog"); root.setAttribute("aria-label", "Просмотр файла");
    root.innerHTML = `<div class="fv-name">${esc(label || "Файл")}</div><div class="fv-body"><div class="fv-note">Загружаю файл…</div></div><div class="fv-bar">${controls.map(button).join("")}</div>`;
    host.appendChild(root);
    open = {root, url: ""};
    document.addEventListener("keydown", onKey, true);
    const body = root.querySelector(".fv-body"), q = k => root.querySelector(`[data-fv="${k}"]`);
    q("close").onclick = close;
    try {
      const res = localFile ? new Response(localFile, {headers:{"content-type":localFile.type}}) : await fetch(href, {credentials: "same-origin"});
      if (!res.ok) throw new Error(res.status === 404 ? "Файл не найден" : "Не удалось открыть файл (" + res.status + ")");
      const name = nameOf(res, label || "file");
      if (!open || open.root !== root) return;
      root.querySelector(".fv-name").textContent = name;
      const excel = /\.(xlsx|xls|xlsm|ods|csv)$/i.test(name);
      const word = /\.(docx|doc|rtf|odt)$/i.test(name);
      const save = address => {
        const a = document.createElement("a");
        a.href = address; a.download = name; document.body.appendChild(a); a.click(); a.remove();
      };
      if (excel || word) {
        if (res.redirected && res.headers.get("content-type")?.includes("text/html")) throw new Error("Войдите заново и повторите попытку");
        if (excel) void showExcel(body, href, localPreview);
        else void showWord(body, href, localPreview);
        if (!localFile) {
          q("save").disabled = false;
          q("save").onclick = () => save(href);
        }
        if (!localFile && (!navigator.share || !navigator.canShare)) {
          await res.body?.cancel();
          return;
        }
      }
      const blob = await res.blob();
      if (!open || open.root !== root) return;
      const mime = blob.type.split(";")[0].toLowerCase();
      if (mime === "text/html" && res.redirected) throw new Error("Войдите заново и повторите попытку");
      const known = new Map([
        ["pdf", "application/pdf"], ["jpg", "image/jpeg"], ["jpeg", "image/jpeg"],
        ["png", "image/png"], ["webp", "image/webp"], ["gif", "image/gif"],
        ["doc", "application/msword"], ["xls", "application/vnd.ms-excel"],
        ["docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"],
        ["xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"]
      ]);
      const ext = name.includes(".") ? name.split(".").pop().toLowerCase() : "";
      const type = !mime || mime === "application/octet-stream" ? known.get(ext) || "application/octet-stream" : mime;
      const file = new File([blob], name, {type});
      open.url = URL.createObjectURL(file);
      if (!excel && !word) {
        if (/pdf/i.test(type) || /\.pdf$/i.test(name)) body.innerHTML = `<iframe src="${open.url}#view=FitH" title="${esc(name)}"></iframe>`;
        else if (/^image\//i.test(type)) body.innerHTML = `<img src="${open.url}" alt="${esc(name)}">`;
        else body.innerHTML = `<div class="fv-note"><b>${esc(name)}</b><p>Этот тип файла нельзя показать здесь. Нажмите «Скачать», чтобы открыть файл в другом приложении.</p></div>`;
      }
      q("save").disabled = false;
      q("save").onclick = () => save(open.url);
      const share = q("share"), payload = {files: [file], title: name};
      try {
        if (!navigator.share || !navigator.canShare?.(payload)) return;
      } catch { return; }
      share.hidden = false;
      share.onclick = async () => {
        if (share.disabled) return;
        share.disabled = true;
        try {
          await navigator.share(payload);
        } catch (e) {
          if (e?.name !== "AbortError") toast(root, "Не удалось отправить файл. Нажмите «Скачать».");
        } finally {
          share.disabled = false;
        }
      };
    } catch (e) {
      if (q("save").disabled) body.innerHTML = `<div class="fv-note">${esc(e.message || "Не удалось открыть файл")}<p><a href="${esc(href)}" target="_blank" rel="noopener">Открыть в новой вкладке</a></p></div>`;
    }
  }

  window.EntryxFileViewer = {
    local(file, context, host) {
      return view('', file.name, host, file, async mode => {
        const data = await new Promise((resolve,reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result).split(',')[1]);
          reader.onerror = reject;
          reader.readAsDataURL(file);
        });
        return fetch('/api/task-file-preview', {method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({...context, mode, name:file.name, data})});
      });
    }
  };
  // На window в фазе перехвата: раньше старого просмотра из push-client.js (он на document и без «Поделиться»).
  window.addEventListener("click", e => {
    if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const el = e.target.closest && e.target.closest('a[href], [data-go]');
    if (!el || el.closest(".fv") || el.hasAttribute("download")) return;
    let url; try { url = new URL(el.getAttribute("href") || el.dataset.go || "", location.href); } catch (err) { return; }
    if (url.origin !== location.origin || !/^\/files\/[^/]+\/?$/.test(url.pathname)) return;
    const href = url.pathname;
    e.preventDefault(); e.stopImmediatePropagation();
    view(href, (el.textContent || "").replace(/^[\s▤▧]+/, "").trim(), el.closest("dialog[open]") || document.body);
  }, true);
})();
