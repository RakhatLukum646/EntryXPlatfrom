"use strict";
// Форма «Новая сделка» для CRM. Те же поля и те же запросы, что у формы на главном экране моста:
// Сделка создаётся на выбранном этапе и назначается менеджеру.
window.crmNewDeal = (() => {
  const types = ["Технические", "Межкомнатные", "Квартирные", "Разные"];
  const channels = ["Звонок", "WhatsApp", "Тендер", "Повторный"];
  const text = (v) =>
    String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const choices = (name, items) =>
    items.map((v) => `<label><input type="radio" name="${name}" value="${v}"><span>${v}</span></label>`).join("");
  const icon = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#2457d6" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/></svg>';
  let dlg, form, known, file, reading, sending, generation, spec;
  let picked = [], dups = [], dupName = "", dupTimer, tzAnswer = "", checked = "";

  function build() {
    dlg = document.createElement("dialog");
    dlg.className = "nd";
    dlg.setAttribute("aria-labelledby", "nd-title");
    dlg.innerHTML = `<form id="nd-form" novalidate>
<div class="nd-handle"></div>
<div class="nd-head"><h2 id="nd-title">Новая сделка</h2><button type="button" class="nd-close">Закрыть</button></div>
<fieldset><legend>Начать с этапа</legend>
<label><input type="radio" name="startStage" value="SALES_NEW" checked><span>Новая сделка</span></label>
<label><input type="radio" name="startStage" value="DOGOVOR"><span>Договор с заказчиком</span></label>
</fieldset>
<small id="nd-contract-hint" class="nd-hint" hidden>Подписанный договор и спецификацию можно загрузить в первой задаче.</small>
<button type="button" class="nd-upload">${icon}<span><b>Загрузить ТЗ или спецификацию</b><small id="nd-file">Ассистент сам заполнит поля ниже</small></span></button>
<input type="file" id="nd-source" accept=".pdf,.docx,.doc,.rtf,.odt,.xlsx,.xls,.xlsm,.ods,.csv,.jpg,.jpeg,.png,.webp,.heic,.heif" multiple hidden>
<div id="nd-actions" class="nd-warning" hidden></div>
<label>ЖК / объект<input name="name" required maxlength="200" placeholder="Например, ЖК Highvill" list="nd-objects" autocomplete="off"></label>
<datalist id="nd-objects"></datalist>
<label>Заказчик<input name="customerCompany" required maxlength="200" placeholder="Компания" list="nd-companies" autocomplete="off"></label>
<datalist id="nd-companies"></datalist>
<label id="nd-manager" hidden>Менеджер<select name="managerLogin"></select></label>
<div class="nd-pair"><label>Контакт<input name="contactName" maxlength="120" placeholder="Имя"></label><label>Телефон<input name="contactPhone" type="tel" maxlength="40" placeholder="+7"></label></div>
<fieldset><legend>Какие двери</legend>${choices("doorType", types)}</fieldset>
<label>Количество, шт<input name="doorsCount" type="number" min="1" max="999999" placeholder="—"></label>
<fieldset><legend>Откуда пришёл</legend>${choices("channel", channels)}</fieldset>
<div id="nd-warning" class="nd-warning" hidden></div>
<div id="nd-error" class="nd-error" role="alert" hidden></div>
<button type="submit" class="nd-submit">Создать сделку</button>
<small class="nd-hint">Обязательно: ЖК и заказчик. Остальное можно позже.</small>
</form>`;
    document.body.append(dlg);
    form = dlg.querySelector("form");
    fetch("/api/whoami").then((r) => (r.ok ? r.json() : null)).then(async (user) => {
      if (!user) return;
      const row = dlg.querySelector("#nd-manager"), pick = row.querySelector("select");
      row.hidden = false;
      if (!user.admin) {
        pick.replaceChildren(new Option(user.name, user.login, true, true));
        pick.disabled = true;
        return;
      }
      pick.replaceChildren(new Option("Выберите менеджера", ""));
      pick.required = true;
      const response = await fetch("/api/sales/managers");
      if (response.ok) pick.append(...(await response.json()).map((m) => new Option(m.name, m.login)));
    }).catch(() => {});
    const source = dlg.querySelector("#nd-source");
    dlg.querySelector(".nd-close").onclick = () => dlg.close();
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
    dlg.querySelector(".nd-upload").onclick = () => source.click();
    source.onchange = () => { const files = Array.from(source.files); source.value = ""; read(files); };
    form.oninput = () => { EntryxValidation.clear(form); refresh(); };
    dlg.querySelector("#nd-actions").addEventListener("click", (e) => {
      const { tz, check, up } = e.target.dataset;
      if (tz === "yes") tzAnswer = "yes";
      if (tz === "no") {
        file = spec = null;
        picked = [];
        set("#nd-file", "PDF, фото, Excel, Word до 25 МБ");
        fail("Файл не приложен: загрузите ТЗ заказчика или создайте сделку без него.");
      }
      if (check) checked = check;
      if (up) {
        const i = +up;
        [picked[i - 1], picked[i]] = [picked[i], picked[i - 1]];
        read(picked.slice());
      }
      refresh();
    });
    form.onsubmit = (e) => { e.preventDefault(); create(); };
  }

  const data = () => Object.fromEntries([...new FormData(form)].map(([k, v]) => [k, v.trim()]).filter(([, v]) => v));
  const set = (id, value) => (dlg.querySelector(id).textContent = value);

  const waiting = () => !!(spec?.question && !tzAnswer) || !!(spec?.needsConfirm && !checked);

  // Ищем на сервере: он видит все открытые сделки, в том числе чужие.
  function findDuplicates(name) {
    if (name === dupName) return;
    dupName = name;
    dups = [];
    clearTimeout(dupTimer);
    if (!name) return;
    dupTimer = setTimeout(async () => {
      try {
        const r = await fetch("/api/sales/duplicates?name=" + encodeURIComponent(name));
        if (r.ok && name === dupName) { dups = await r.json(); refresh(); }
      } catch { /* сервер проверит ещё раз при создании */ }
    }, 300);
  }

  function actions() {
    let out = "";
    if (picked.length > 1) out += picked.map((f, i) => `<div>${i + 1}. ${text(f.name)}${i ? ` <button type="button" data-up="${i}">↑ выше</button>` : ""}</div>`).join("");
    if (spec?.question && !tzAnswer) out += `<div>${text(spec.question)} <button type="button" data-tz="yes">Да</button> <button type="button" data-tz="no">Нет, это другой документ</button></div>`;
    if (spec?.needsConfirm && !checked) out += '<div>Проверьте сводку распознавания. <button type="button" data-check="confirmed">Сводка верна</button> <button type="button" data-check="skipped">Продолжить без проверки</button></div>';
    return out;
  }

  function refresh() {
    const d = data(),
      startsWithContract = d.startStage === "DOGOVOR",
      warning = dlg.querySelector("#nd-warning"),
      questions = dlg.querySelector("#nd-actions");
    dlg.querySelector(".nd-upload").hidden = startsWithContract;
    dlg.querySelector("#nd-contract-hint").hidden = !startsWithContract;
    findDuplicates(d.name || "");
    warning.hidden = !dups.length;
    warning.innerHTML = dups.map((x) => `Похоже, сделка «${text(x.name)}» уже есть (${text(x.stage)}, ${text(x.manager)}).` +
      (x.id ? ` <a href="#deal/${encodeURIComponent(x.id)}">Открыть её</a>` : "")).join("<br>");
    questions.innerHTML = startsWithContract ? "" : actions();
    questions.hidden = !questions.innerHTML;
    const button = dlg.querySelector(".nd-submit");
    button.setAttribute("aria-busy", String(sending));
    button.textContent = sending ? "Создаю…" : dups.length ? "Всё равно создать новую" : "Создать сделку";
    if (spec && file) {
      const facts = spec.fields;
      const parts = [file.name, spec.warning || spec.summary || "ТЗ"];
      if (facts.doorsCount && d.doorsCount && Number(d.doorsCount) !== Number(facts.doorsCount))
        parts.push(`В форме ${d.doorsCount} шт, в ТЗ ${facts.doorsCount} шт. Какое верное?`);
      set("#nd-file", parts.join(" · "));
    }
  }

  async function suggest(id) {
    try {
      const r = await fetch("/api/sales/suggestions");
      if (!r.ok) return;
      const rows = await r.json();
      if (id !== generation) return;
      known = rows;
      for (const [list, key] of [["#nd-objects", "name"], ["#nd-companies", "customerCompany"]])
        dlg.querySelector(list).innerHTML = [...new Set(rows.map((x) => x[key]).filter(Boolean))]
          .map((x) => `<option value="${text(x)}"></option>`).join("");
      refresh();
    } catch { /* подсказки не обязательны */ }
  }

  async function post(path, options) {
    const r = await fetch("/api/sales/" + path, { method: "POST", ...options });
    const result = await r.json().catch(() => ({}));
    if (!r.ok) throw Error(typeof result.detail === "string" ? result.detail : "Проверьте поля сделки и права доступа.");
    return result;
  }

  function fail(message) {
    const box = dlg.querySelector("#nd-error");
    box.hidden = !message;
    box.textContent = message || "";
  }

  async function read(files) {
    if (!files.length || sending || data().startStage === "DOGOVOR") return;
    const batch = (picked = files);
    file = files[0];
    spec = null;
    tzAnswer = checked = "";
    reading = true;
    fail("");
    set("#nd-file", "Разбираю спецификацию…");
    refresh();
    const body = new FormData();
    batch.forEach((f) => body.append("file", f));
    try {
      const result = await post("preview", { body });
      if (batch !== picked) return;
      const current = data();
      for (const [k, v] of Object.entries(result.fields))
        if (v && !current[k] && form.elements.namedItem(k)) form.elements.namedItem(k).value = v;
      spec = result;
    } catch (e) {
      if (batch === picked) { file = null; picked = []; set("#nd-file", "Ассистент сам заполнит поля ниже"); fail(e.message); }
    } finally {
      if (batch === picked || !picked.length) { reading = false; refresh(); }
    }
  }

  async function create() {
    const d = data();
    const useSource = d.startStage !== "DOGOVOR";
    if (sending) return;
    EntryxValidation.clear(form);
    const issues = EntryxValidation.inputs(form);
    if (useSource && (reading || waiting())) issues.push([
      dlg.querySelector(reading ? ".nd-upload" : "#nd-actions"),
      reading ? "Дождитесь распознавания файла." : "Ответьте на вопрос о документе или подтвердите сводку.",
    ]);
    if (EntryxValidation.show(issues)) return;
    if (dups.length) d.confirmedDuplicate = true; // кнопка уже называется «Всё равно создать»
    if (useSource && tzAnswer) d.tzAnswer = tzAnswer;
    if (useSource && checked) d.summaryChecked = checked;
    sending = true;
    fail("");
    refresh();
    try {
      let result;
      if (file && useSource) {
        const body = new FormData();
        body.append("draft", JSON.stringify(d));
        picked.forEach((f) => body.append("file", f));
        result = await post("with-source", { body });
      } else {
        result = await post("deals", { headers: { "Content-Type": "application/json" }, body: JSON.stringify(d) });
      }
      dlg.close();
      location.hash = "deal/" + result.id;
    } catch (e) {
      fail(e.message);
      dupName = "";
    } finally {
      sending = false;
      refresh();
    }
  }

  window.addEventListener("hashchange", () => dlg?.open && dlg.close());

  return function open() {
    if (!dlg) build();
    generation++;
    form.reset();
    known = [];
    file = spec = null;
    picked = [];
    dups = [];
    dupName = tzAnswer = checked = "";
    reading = sending = false;
    fail("");
    set("#nd-file", "PDF, фото, Excel, Word до 25 МБ");
    suggest(generation);
    refresh();
    dlg.showModal();
    dlg.scrollTop = 0;
  };
})();
