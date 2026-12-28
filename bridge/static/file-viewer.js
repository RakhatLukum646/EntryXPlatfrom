/* Просмотр любого файла из карточек: PDF и картинки внутри приложения, сверху «Поделиться», «Скачать», «Закрыть».
   Перехватывает ссылки /files/<id> (и кнопки с data-go="/files/…"), остальной код страниц не трогает. */
(() => {
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const style = document.createElement("style");
  style.textContent = `.fv{position:fixed;inset:0;z-index:2147483000;background:#f4f4f1;display:flex;flex-direction:column;font:15px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;color:#111}
.fv-bar{display:flex;align-items:center;gap:8px;padding:10px 12px;padding-top:max(10px,env(safe-area-inset-top));background:#fff;border-bottom:1px solid #e3e3df}
.fv-name{flex:1;min-width:0;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fv-bar button,.fv-bar a{height:38px;padding:0 14px;border:1px solid #d8d8d3;border-radius:19px;background:#fff;color:#111;font:inherit;font-weight:600;cursor:pointer;display:inline-flex;align-items:center;text-decoration:none;white-space:nowrap}
.fv-bar button[hidden]{display:none}
.fv-bar button:disabled{opacity:.5;cursor:default}
.fv-bar .fv-main{background:#111;color:#fff;border-color:#111}
.fv-body{flex:1;min-height:0;display:flex;align-items:center;justify-content:center;overflow:auto}
.fv-body iframe{width:100%;height:100%;border:0;background:#fff}
.fv-body img{max-width:100%;max-height:100%;object-fit:contain}
.fv-note{max-width:320px;text-align:center;color:#666;padding:24px}
.fv-toast{position:absolute;left:50%;bottom:24px;transform:translateX(-50%);background:#111;color:#fff;border-radius:18px;padding:8px 16px;font-size:14px}
<<<<<<< HEAD
.fv-bar button{flex:none;width:40px;padding:0;justify-content:center}.fv-bar button[hidden]{display:none}
@media(max-width:480px){.fv-bar{gap:5px;padding-left:8px;padding-right:8px}}`;
=======
@media(max-width:480px){.fv-bar{flex-wrap:wrap}.fv-name{flex-basis:100%}.fv-bar button,.fv-bar a{flex:1;justify-content:center;padding:0 6px;font-size:14px}}`;
>>>>>>> 457de01e94b5756ebeccadd2c96ae370433ff0ca
  style.textContent += `.fv-excel{flex:1;align-self:stretch;min-height:0;min-width:0;overflow:auto;background:#fff;padding:12px}
.fv-excel select{max-width:100%;font:inherit;margin-bottom:10px}.fv-excel table{border-collapse:collapse;font-size:13px}
.fv-excel td,.fv-excel th{padding:5px 9px;border:1px solid #ddd;min-width:50px;max-width:440px;overflow-wrap:anywhere}.fv-excel th{background:#f3f3f0;color:#666}.fv-excel p{font-size:13px;color:#666}`;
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
  const button = ([key, label, path, state]) => `<button type="button" data-fv="${key}" aria-label="${label}" title="${label}" ${state}><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${path}"/></svg></button>`;
  const nameOf = (res, fallback) => {
    const h = res.headers.get("content-disposition") || "";
    const star = /filename\*=UTF-8''([^;]+)/i.exec(h), plain = /filename="?([^";]+)"?/i.exec(h);
    try { if (star) return decodeURIComponent(star[1]); } catch (e) { /* имя не раскодировалось */ }
    return plain ? plain[1] : fallback;
  };

  async function showExcel(body, href) {
    body.innerHTML = '<div class="fv-note">Открываю таблицу…</div>';
    try {
      const response = await fetch(href + '?preview=excel', {credentials:"same-origin"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Не удалось открыть таблицу");
      body.innerHTML = '<div class="fv-excel"><select aria-label="Лист Excel"></select><div></div></div>';
      const select = body.querySelector("select"), panel = select.nextElementSibling;
      select.replaceChildren(...data.sheets.map((sheet, index) => new Option(sheet.name, index)));
      select.onchange = () => {
        const sheet = data.sheets[Number(select.value)];
        panel.innerHTML = (data.limited ? '<p>Предпросмотр до 150 строк и 24 столбцов на лист. Полная таблица доступна при скачивании.</p>' : '') +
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

  async function view(href, label, host = document.body) {
    close();
    const root = document.createElement("div");
    root.className = "fv"; root.setAttribute("role", "dialog"); root.setAttribute("aria-label", "Просмотр файла");
<<<<<<< HEAD
    root.innerHTML = `<div class="fv-bar">${button(controls[0])}<span class="fv-name">${esc(label || "Файл")}</span>${button(controls[1])}${button(controls[2])}</div><div class="fv-body"><div class="fv-note">Загружаю файл…</div></div>`;
=======
    root.innerHTML = `<div class="fv-bar"><span class="fv-name">${esc(label || "Файл")}</span><button type="button" data-fv="share" hidden>Поделиться</button><button type="button" class="fv-main" data-fv="save" disabled>Скачать</button><button type="button" data-fv="close">Закрыть</button></div><div class="fv-body"><div class="fv-note">Загружаю файл…</div></div>`;
>>>>>>> 457de01e94b5756ebeccadd2c96ae370433ff0ca
    host.appendChild(root);
    open = {root, url: ""};
    document.addEventListener("keydown", onKey, true);
    const body = root.querySelector(".fv-body"), q = k => root.querySelector(`[data-fv="${k}"]`);
    q("close").onclick = close;
    try {
      const res = await fetch(href, {credentials: "same-origin"});
      if (!res.ok) throw new Error(res.status === 404 ? "Файл не найден" : "Не удалось открыть файл (" + res.status + ")");
      const blob = await res.blob(), name = nameOf(res, label || "file");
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
      root.querySelector(".fv-name").textContent = name;
<<<<<<< HEAD
      if (/pdf/i.test(type) || /\.pdf$/i.test(name)) body.innerHTML = `<iframe src="${open.url}#view=FitH" title="${esc(name)}"></iframe>`;
=======
      if (type === "application/pdf") body.innerHTML = `<iframe src="${open.url}" title="${esc(name)}"></iframe>`;
>>>>>>> 457de01e94b5756ebeccadd2c96ae370433ff0ca
      else if (/^image\//i.test(type)) body.innerHTML = `<img src="${open.url}" alt="${esc(name)}">`;
      else if (/\.(xlsx|xls|xlsm|ods|csv)$/i.test(name)) void showExcel(body, href);
      else body.innerHTML = `<div class="fv-note"><b>${esc(name)}</b><p>Этот тип файла нельзя показать здесь. Нажмите «Скачать», чтобы открыть файл в другом приложении.</p></div>`;
      q("save").disabled = false;
      q("save").onclick = () => { const a = document.createElement("a"); a.href = open.url; a.download = name; document.body.appendChild(a); a.click(); a.remove(); };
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
      body.innerHTML = `<div class="fv-note">${esc(e.message || "Не удалось открыть файл")}<p><a href="${esc(href)}" target="_blank" rel="noopener">Открыть в новой вкладке</a></p></div>`;
    }
  }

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
