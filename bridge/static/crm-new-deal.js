"use strict";
// Форма «Новая сделка» для CRM. Те же поля и те же запросы, что у формы на главном экране моста:
// Сделка создаётся на выбранном этапе и назначается менеджеру.
window.crmNewDeal = (() => {
  const types = ["Технические", "Межкомнатные", "Квартирные", "Разные"];
  const channels = ["Звонок", "WhatsApp", "Тендер", "Повторный"];
  const text = (v) =>
    String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const norm = (x) => (x || "").toLowerCase().replace(/^жк\s+/, "").replace(/[^а-яёa-z0-9]/g, "");
  const similar = (a, b) => a && b && (a === b || (Math.min(a.length, b.length) > 3 && (a.includes(b) || b.includes(a))));
  const choices = (name, items) =>
    items.map((v) => `<label><input type="radio" name="${name}" value="${v}"><span>${v}</span></label>`).join("");
  const icon = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#2457d6" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/></svg>';
  let dlg, form, known, file, reading, sending, generation, spec;

  function build() {
    dlg = document.createElement("dialog");
    dlg.className = "nd";
    dlg.setAttribute("aria-labelledby", "nd-title");
    dlg.innerHTML = `<form id="nd-form" novalidate>
<div class="nd-handle"></div>
<div class="nd-head"><h2 id="nd-title">Новая сделка</h2><button type="button" class="nd-close">Закрыть</button></div>
<fieldset><legend>Начать с этапа</legend>
<label><input type="radio" name="startStage" value="SALES_NEW" checked><span>П1 · Новая сделка</span></label>
<label><input type="radio" name="startStage" value="DOGOVOR"><span>Договор с заказчиком</span></label>
</fieldset>
<small id="nd-contract-hint" class="nd-hint" hidden>Подписанный договор и спецификацию можно загрузить в первой задаче.</small>
<button type="button" class="nd-upload">${icon}<span><b>Загрузить ТЗ или спецификацию</b><small id="nd-file">Ассистент сам заполнит поля ниже</small></span></button>
<input type="file" id="nd-source" accept=".pdf,.docx,.doc,.xlsx,.xls" hidden>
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
<button type="submit" class="nd-submit" disabled>Создать сделку</button>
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
    source.onchange = () => read(source);
    form.oninput = refresh;
    form.onsubmit = (e) => { e.preventDefault(); create(); };
  }

  const data = () => Object.fromEntries([...new FormData(form)].map(([k, v]) => [k, v.trim()]).filter(([, v]) => v));
  const ready = (d) => d.name && d.customerCompany;
  const set = (id, value) => (dlg.querySelector(id).textContent = value);

  function refresh() {
    const d = data(),
      hit = known.find((x) => similar(norm(x.name), norm(d.name))) ||
        known.find((x) => similar(norm(x.customerCompany), norm(d.customerCompany))),
      warning = dlg.querySelector("#nd-warning");
    dlg.querySelector(".nd-upload").hidden = d.startStage === "DOGOVOR";
    dlg.querySelector("#nd-contract-hint").hidden = d.startStage !== "DOGOVOR";
    warning.hidden = !hit;
    warning.innerHTML = hit
      ? `Похоже, такая сделка уже есть — ${text(hit.name)} · ${text(hit.stage === "SALES_NEW" ? "П1" : hit.stage)}. <a href="#deal/${encodeURIComponent(hit.id)}">Открыть её</a> или создать новую?`
      : "";
    const button = dlg.querySelector(".nd-submit");
    button.disabled = !ready(d) || sending || reading;
    button.textContent = sending ? "Создаю…" : "Создать сделку";
    if (spec && file) {
      const facts = spec.fields;
      const parts = [file.name, spec.warning || ["ТЗ", facts.doorType, facts.doorsCount && facts.doorsCount + " шт.", spec.size].filter(Boolean).join(" · ")];
      if (facts.doorsCount && d.doorsCount && Number(d.doorsCount) !== Number(facts.doorsCount))
        parts.push(`В форме ${d.doorsCount} шт., в ТЗ ${facts.doorsCount} шт. Проверьте количество.`);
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

  async function read(input) {
    const picked = input.files[0];
    input.value = "";
    if (!picked || sending) return;
    file = picked;
    spec = null;
    reading = true;
    fail("");
    set("#nd-file", "Разбираю спецификацию…");
    refresh();
    const body = new FormData();
    body.append("file", picked);
    try {
      const result = await post("preview", { body });
      if (file !== picked) return;
      const current = data();
      for (const [k, v] of Object.entries(result.fields))
        if (v && !current[k] && form.elements.namedItem(k)) form.elements.namedItem(k).value = v;
      spec = result;
    } catch (e) {
      if (file === picked) { file = null; set("#nd-file", "Ассистент сам заполнит поля ниже"); fail(e.message); }
    } finally {
      if (!file || file === picked) { reading = false; refresh(); }
    }
  }

  async function create() {
    const d = data();
    if (sending || reading || !ready(d)) return;
    if (dlg.querySelector("#nd-warning:not([hidden])")) {
      if (!confirm("Похожая сделка уже существует. Создать новую?")) return;
      d.confirmedDuplicate = true;
    }
    sending = true;
    fail("");
    refresh();
    try {
      let result;
      if (file && d.startStage !== "DOGOVOR") {
        const body = new FormData();
        body.append("draft", JSON.stringify(d));
        body.append("file", file);
        result = await post("with-source", { body });
      } else {
        result = await post("deals", { headers: { "Content-Type": "application/json" }, body: JSON.stringify(d) });
      }
      dlg.close();
      location.hash = "deal/" + result.id;
    } catch (e) {
      fail(e.message);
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
    reading = sending = false;
    fail("");
    set("#nd-file", "PDF, Word или Excel до 25 МБ");
    suggest(generation);
    refresh();
    dlg.showModal();
    dlg.scrollTop = 0;
  };
})();
