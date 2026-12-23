/* Заявка на логистику «ЛГ-NNN»: форма в карточке задачи, экран «Отправлено», схема деления сделки.
   Общие помощники (S, esc, ic, toast, plural, loadMe, renderPhone) — из chat.html. */
const LG = {}; // id задачи → черновик заявки

const lgTruckIcon = '<svg width="34" height="24" viewBox="0 0 34 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M2 3h19v14H2z"/><path d="M21 8h6l5 5v4H21z"/><circle cx="8" cy="19" r="2.6" fill="#fff"/><circle cx="26" cy="19" r="2.6" fill="#fff"/></svg>';
const lgGripIcon = '<svg width="12" height="18" viewBox="0 0 12 18" fill="currentColor" aria-hidden="true"><circle cx="3" cy="3" r="1.7"/><circle cx="9" cy="3" r="1.7"/><circle cx="3" cy="9" r="1.7"/><circle cx="9" cy="9" r="1.7"/><circle cx="3" cy="15" r="1.7"/><circle cx="9" cy="15" r="1.7"/></svg>';
const lgDoors = n => `${n} ${plural(n, "дверь", "двери", "дверей")}`;
// «Попросить Данила», «задача у Данила»; женские имена вроде «Асель» не склоняются.
const lgWhom = name => /^(Данил|Руслан|Ерлан|Тимур|Арман)$/.test(name) ? name + "а" : name;
const lgFactory = name => /завод/i.test(name) ? name : "Завод " + name;
const lgGrip = what => `<button type="button" class="lg-grip" data-grip="1" aria-label="Переставить ${esc(what)}: тяните или нажимайте стрелки вверх и вниз">${lgGripIcon}</button>`;

async function lgApi(path, body) {
  const r = await fetch(path, body ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)} : undefined);
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "мост ответил " + r.status);
  return d;
}

async function lgLoad(id) {
  const st = LG[id];
  try {
    const form = await lgApi(`/api/logistics-request?agent=${encodeURIComponent(S.agent)}&task_id=${encodeURIComponent(id)}`);
    Object.assign(st, {form, points: form.points, error: ""});
  } catch (e) { st.error = e.message; }
  renderPhone();
}

const lgDeal = (st, id) => st.form.deals.find(d => d.id === id) || {name: "Заказ", manager: "", doors: 0};
// «из N»: все двери заказа минус то, что уже стоит в других точках этой заявки.
const lgFree = (st, pi, ri) => {
  const id = st.points[pi].rows[ri].deal;
  let taken = 0;
  st.points.forEach((p, i) => p.rows.forEach((r, k) => { if (r.deal === id && (i !== pi || k !== ri)) taken += Number(r.doors) || 0; }));
  return Math.max(lgDeal(st, id).doors - taken, 0);
};
function lgTotals(st) {
  const rows = st.points.flatMap(p => p.rows);
  const doors = rows.reduce((n, r) => n + (Number(r.doors) || 0), 0), deals = new Set(rows.map(r => r.deal)).size, f = st.points.length;
  return `${lgDoors(doors)} · ${deals} ЖК · ${f} ${plural(f, "завод", "завода", "заводов")}`;
}
const lgRestText = (st, pi, ri) => {
  const n = lgFree(st, pi, ri), q = Number(st.points[pi].rows[ri].doors) || 0;
  if (!n) return "Все двери уже в другой точке: сначала уменьшите там";
  return q > n ? `В заказе свободно только ${n}` : q < 1 ? "Укажите, сколько дверей грузить" : q < n ? `Остальные ${n - q} останутся ждать` : "";
};
// Заказ грузят и на другом заводе, только пока часть его стоит у своего поставщика.
const lgAtHome = (st, id) => st.points.some(p => p.factory === lgDeal(st, id).factory && p.rows.some(r => r.deal === id));
function lgPrune(st) { for (const p of st.points) p.rows = p.rows.filter(r => lgAtHome(st, r.deal)); }
const lgReady = st => !!st.vehicle && !!st.date && st.points.some(p => p.rows.length)
  && st.points.every((p, i) => p.factory && p.rows.length && p.rows.every((r, k) => Number(r.doors) >= 1 && Number(r.doors) <= lgFree(st, i, k)));
const lgDraft = st => ({vehicle: st.vehicle, date: st.date, points: st.points.map(p => ({factory: p.factory, rows: p.rows.map(r => ({deal: r.deal, doors: Number(r.doors) || 0}))})), unload: st.unload || []});

function lgPointHTML(t, st, p, pi) {
  const used = new Set(st.points.filter((x, i) => i !== pi).map(x => x.factory));
  const inForm = new Set(st.points.flatMap(x => x.rows.map(r => r.deal)));
  const options = st.form.factories.filter(f => !used.has(f));
  const candidates = st.form.deals.filter(d => d.factory === p.factory && !inForm.has(d.id) && d.doors);
  const here = new Set(p.rows.map(r => r.deal));
  const also = st.form.deals.filter(d => d.factory !== p.factory && !here.has(d.id) && lgAtHome(st, d.id) && d.doors > 1);
  const pick = (d, note) => `<button type="button" data-lg="add-row" data-id="${t.id}" data-p="${pi}" data-deal="${d.id}"><b>${esc(d.name)}</b><span>${note}</span></button>`;
  const rows = p.rows.map((r, ri) => {
    const d = lgDeal(st, r.deal);
    return `<div class="lg-row" data-sort-item="${ri}">${lgGrip(d.name)}<div class="lg-name"><b>${esc(d.name)}</b><span>Менеджер ${esc(d.manager)}</span><em data-rest="${pi}:${ri}">${esc(lgRestText(st, pi, ri))}</em></div>
      <input type="number" class="lg-qty" min="1" max="${lgFree(st, pi, ri)}" inputmode="numeric" aria-label="Дверей из ${esc(d.name)}" data-k="lg:${t.id}:${pi}:${ri}" data-lgqty="${t.id}:${pi}:${ri}" value="${esc(r.doors)}"><span class="lg-of" data-of="${pi}:${ri}">из ${lgFree(st, pi, ri)}</span>
      <button type="button" class="lg-x" data-lg="drop-row" data-id="${t.id}" data-p="${pi}" data-r="${ri}" aria-label="Убрать ${esc(d.name)} из заявки">×</button></div>`;
  }).join("");
  const add = st.adding === pi
    ? `<div class="lg-add"><div class="lg-add-h">Ждут логистику · поставщик — ${esc(p.factory)}</div>${candidates.map(d => pick(d, `${lgDoors(d.doors)} · ${esc(d.manager)}`)).join("") || '<p>Других заказов с этого завода нет.</p>'}${also.length ? `<div class="lg-add-h">Уже в машине · часть грузится здесь</div>${also.map(d => pick(d, "поставщик " + esc(d.factory))).join("")}` : ""}</div>` : "";
  return `<div class="lg-point" data-sort-item="${pi}"><div class="lg-point-h">${lgGrip("точку погрузки " + (pi + 1))}<span class="lg-num">${pi + 1}</span>
      <label class="lg-fac"><span>Точка погрузки</span><select data-lgfac="${t.id}:${pi}" data-k="lgf:${t.id}:${pi}"><option value="">Выберите завод</option>${options.map(f => `<option value="${esc(f)}"${f === p.factory ? " selected" : ""}>${esc(lgFactory(f))}</option>`).join("")}</select></label>
      ${st.points.length > 1 ? `<button type="button" class="lg-x" data-lg="drop-point" data-id="${t.id}" data-p="${pi}" aria-label="Убрать точку погрузки ${pi + 1}">×</button>` : ""}</div>
    <div data-sort="rows" data-id="${t.id}" data-p="${pi}">${rows}</div>
    ${p.factory ? `<button type="button" class="lg-link" data-lg="adding" data-id="${t.id}" data-p="${pi}" aria-expanded="${st.adding === pi}">+ Добавить ЖК</button>` : ""}${add}</div>`;
}

function lgLoadingHTML(t, st) {
  const n = st.form.others;
  const ask = n ? `Юль, собери заявку на машину. В неё можно добавить другие ЖК, которые ждут логистику — сейчас таких ${n}.`
    : "Юль, собери заявку на машину. Других ЖК, которые ждут логистику, сейчас нет.";
  const card = (key, name, sub) => `<button type="button" role="radio" aria-checked="${st.vehicle === key}" class="lg-veh${st.vehicle === key ? " on" : ""}" data-lg="vehicle" data-id="${t.id}" data-v="${key}">${lgTruckIcon}<b>${name}</b><span>${sub}</span></button>`;
  const origin = lgDeal(st, st.form.origin).name;
  let h = `<p class="tk-ask">${esc(ask)}</p><div class="lg-box"><b class="lg-title">Тип машины</b><div class="lg-vehs" role="radiogroup" aria-label="Тип машины">${card("fura", "Фура", "20 т, тент")}${card("gazelle", "Газель", "до 2 т")}</div><span class="hint">Одна заявка — одна машина. Нужна вторая машина — сделайте вторую заявку.</span></div>`;
  if (st.vehicle) h += `<div class="lg-total"><span>В машине</span><b data-total="${t.id}">${esc(lgTotals(st))}</b></div>`;
  h += `<div class="lg-stack${st.vehicle ? "" : " lg-off"}"${st.vehicle ? "" : " inert"}><div class="lg-stack" data-sort="points" data-id="${t.id}">${st.points.map((p, i) => lgPointHTML(t, st, p, i)).join("")}</div>`;
  if (!st.vehicle) return h + `</div><span class="hint">${esc(origin)} уже стоит в первой точке погрузки — его можно убрать или перенести после выбора машины.</span><button type="button" class="lg-main" data-lg="next" data-id="${t.id}">Далее · точки разгрузки</button>`;
  return h + `<button type="button" class="lg-link" data-lg="add-point" data-id="${t.id}">+ Добавить точку погрузки</button>
    <label class="lg-date"><span>Желаемая дата погрузки</span><input type="date" data-lgdate="${t.id}" data-k="lgd:${t.id}" value="${esc(st.date || "")}"></label></div>
    <span class="hint">Тяните за ⠿, чтобы поменять порядок заводов и ЖК внутри завода. Кто грузится первым — лежит глубже всех.</span>
    ${st.error ? `<span class="hint bad" role="alert">${esc(st.error)}</span>` : ""}
    <button type="button" class="lg-main" data-lg="next" data-id="${t.id}"${st.busy ? " aria-busy=\"true\"" : ""}>Далее · точки разгрузки</button>`;
}

// Первое предложение ошибки — жирным: в нём названо, что не так.
const lgMessage = m => { const i = m.indexOf(". "); return i < 0 ? `<b>${esc(m)}</b>` : `<b>${esc(m.slice(0, i + 1))}</b> ${esc(m.slice(i + 2))}`; };

function lgUnloadHTML(t, st) {
  const c = st.check, bad = new Set(c.conflicts.flatMap(x => [x.first, x.second]));
  const stops = c.unload.map((s, i) => `<div class="lg-stop" data-sort-item="${s.id}">${lgGrip(s.name)}<span class="lg-circle${bad.has(s.id) ? " bad" : ""}">${i + 1}</span>
    <div class="lg-name"><b>${esc(s.name)} <small>· ${s.doors} дв.</small></b><span>${s.gis ? esc(s.address || "адрес по ссылке 2GIS") : "нет адреса"}</span>${s.gis ? "" : "<em class=\"bad\">Нет ссылки 2GIS в сделке</em>"}</div>
    ${s.gis ? `<a class="lg-gis" href="${esc(s.gis)}" target="_blank" rel="noopener">2GIS</a>` : ""}</div>`).join("");
  let h = `<p class="tk-ask">Точки разгрузки подставил из сделок. Поставь порядок: кто первый на маршруте.</p>
    <div class="lg-total"><span>В машине</span><b>${esc(lgTotals(st))}</b></div>
    <div class="lg-box"><span class="hint">Порядок погрузки</span><div class="lg-chain">${c.loading.map(n => `<b>${esc(n)}</b>`).join("<i>→</i>")}</div></div>
    <div class="lg-box"><b class="lg-title">Порядок разгрузки</b><div data-sort="unload" data-id="${t.id}">${stops}</div></div>
    <span class="hint">Адреса взяты из ссылок 2GIS в сделках. Вводить ничего не нужно, только порядок.</span>`;
  const problems = [
    ...c.errors.map(m => `<div class="lg-err"><p>${lgMessage(m)}</p></div>`),
    ...c.conflicts.slice(0, 3).map(x => `<div class="lg-err"><p>⚠ ${lgMessage(x.message)}</p></div>`),
    ...(c.conflicts.length > 3 ? [`<div class="lg-err"><p>и ещё ${c.conflicts.length - 3}</p></div>`] : []),
    ...c.missing_gis.map(m => {
      const s = c.unload.find(x => x.id === m.deal) || {};
      return `<div class="lg-err"><p>⚠ ${lgMessage(m.message)}</p>${s.asked ? `<span>Задача у ${esc(lgWhom(m.manager))}: ждём ссылку.</span>`
        : `<button type="button" class="lg-ask" data-lg="ask-gis" data-id="${t.id}" data-deal="${m.deal}">Попросить ${esc(lgWhom(m.manager))} добавить 2GIS</button>`}</div>`;
    }),
  ];
  if (problems.length) h += `<div class="lg-errors" role="alert">${problems.join("")}</div>`;
  else h += '<div class="lg-ok">Порядок правильный: кто грузится последним, тот выгружается первым.</div>';
  if (st.error) h += `<span class="hint bad" role="alert">${esc(st.error)}</span>`;
  h += `<button type="button" class="lg-main" data-lg="send" data-id="${t.id}"${c.can_send && !st.busy ? "" : " disabled"}>${st.busy ? "Отправляю…" : "Отправить Руслану"}</button>`;
  if (!c.can_send) h += '<span class="hint">Кнопка станет активной, когда порядок сойдётся и у всех ЖК будет адрес.</span>';
  return h + `<button type="button" class="lg-link" data-lg="back" data-id="${t.id}">← Изменить погрузку</button>`;
}

// Карточка задачи «Отправить заявку на логистику».
function requestHTML(t) {
  if (!LG[t.id]) { LG[t.id] = {step: 1, vehicle: "", date: "", adding: null, error: ""}; lgLoad(t.id); }
  const st = LG[t.id];
  let h = `<div class="tk-top"><span class="pill act">Нужно действие</span><span class="tk-meta">Шаг 3 · Заявка на логистику${t.due_date ? " · до " + esc(t.due_date) : ""}</span></div>`;
  if (!st.form) h += st.error ? `<span class="hint bad">${esc(st.error)}</span><button type="button" class="btn sm" data-lg="reload" data-id="${t.id}">Повторить</button>` : '<span class="hint">Собираю заказы, которые ждут логистику…</span>';
  else h += st.step === 2 && st.check ? lgUnloadHTML(t, st) : lgLoadingHTML(t, st);
  return `<div class="m task lgf" id="t-${t.id}" data-activity="${esc(t.id)}">${h}${waitButton(t)}</div>`;
}

async function lgCheck(id) {
  const st = LG[id], n = st.asked = (st.asked || 0) + 1;
  try {
    const check = await lgApi("/api/logistics-request/check", {agent: S.agent, task_id: id, draft: lgDraft(st)});
    if (n !== st.asked) return; // пока проверяли, порядок поменяли ещё раз
    Object.assign(st, {check, unload: check.unload.map(s => s.id), error: ""});
  } catch (e) { st.error = e.message; }
  renderPhone();
}

async function lgAction(ds) {
  const st = LG[ds.id];
  if (!st) return;
  const pi = Number(ds.p);
  if (ds.lg === "reload") { delete LG[ds.id]; }
  else if (ds.lg === "vehicle") st.vehicle = ds.v;
  else if (ds.lg === "adding") st.adding = st.adding === pi ? null : pi;
  else if (ds.lg === "add-row") {
    // По умолчанию — всё, что ещё свободно; у заказа, который уже в машине целиком, число впишут сами.
    st.points[pi].rows.push({deal: ds.deal, doors: ""});
    const ri = st.points[pi].rows.length - 1;
    st.points[pi].rows[ri].doors = lgFree(st, pi, ri) || "";
    st.adding = null; st.unload = null;
  }
  else if (ds.lg === "drop-row") { st.points[pi].rows.splice(Number(ds.r), 1); lgPrune(st); st.unload = null; }
  else if (ds.lg === "add-point") { st.points.push({factory: "", rows: []}); st.adding = null; }
  else if (ds.lg === "drop-point") { st.points.splice(pi, 1); lgPrune(st); st.adding = null; st.unload = null; }
  else if (ds.lg === "back") { st.step = 1; st.error = ""; }
  else if (ds.lg === "next") {
    if (st.busy) return;
    if (!lgReady(st)) {
      const card = $("t-" + ds.id);
      const field = !st.vehicle ? card?.querySelector('.lg-vehs') :
        !st.date ? card?.querySelector('[data-lgdate]') : card?.querySelector('[data-sort="points"]');
      if (card) EntryxValidation.clear(card);
      EntryxValidation.show([[field, !st.vehicle ? "Выберите тип машины." :
        !st.date ? "Укажите дату погрузки." : "Проверьте заводы, заказы и количество дверей в точках погрузки."]]);
      return;
    }
    st.busy = true; renderPhone();
    st.unload = null; // порядок разгрузки по умолчанию — обратный погрузке
    await lgCheck(ds.id);
    st.busy = false;
    if (!st.error) { st.step = 2; S.focus = ds.id; S.focusLit = true; }
  } else if (ds.lg === "ask-gis") {
    try { toast(esc((await lgApi("/api/logistics-request/ask-gis", {agent: S.agent, task_id: ds.id, deal: ds.deal})).reply)); }
    catch (e) { toast(esc(e.message)); }
    await lgCheck(ds.id); return;
  } else if (ds.lg === "send") {
    if (st.busy) return;
    st.busy = true; st.error = ""; renderPhone();
    try {
      const result = await lgApi("/api/logistics-request/send", {agent: S.agent, task_id: ds.id, draft: lgDraft(st)});
      delete LG[ds.id];
      toast(`Заявка ${esc(result.number)} ушла Руслану.`);
      S.scroll[S.scr + ":" + (S.pid || "")] = {bottom: true};
      await loadMe(); loadInbox();
    } catch (e) { st.busy = false; st.error = e.message; await lgCheck(ds.id); st.error = e.message; }
  }
  renderPhone();
}

/* ---------- экран «Отправлено» (в ленте сделки, под ответом) ---------- */
const LG_SPLITS = {};
const LG_COUNT = ["", "", "двух", "трёх", "четырёх", "пяти", "шести", "семи", "восьми", "девяти", "десяти"];
function requestSentHTML(q) {
  const line = (title, sub, half) => `<li class="${half ? "half" : ""}"><b>${esc(title)}</b>${sub ? `<span>${esc(sub)}</span>` : ""}</li>`;
  const changed = [line("Руслану ушла одна заявка", q.instead_of > 1 ? "вместо " + (LG_COUNT[q.instead_of] || q.instead_of) : "")];
  if (q.closed.length) changed.push(line("Задачи закрыты у " + q.closed.join(", "), "в каждой ссылка на " + q.number));
  if (q.moved.length) changed.push(line(`${q.moved.join(", ")} → «Машина и водитель»`, "забрали полностью"));
  for (const s of q.split) changed.push(line(`${s.name} разделён на две сделки`, `${s.going} из ${s.total} едет, ${s.rest} из ${s.total} ждёт следующую машину`, true));
  const links = q.split.map(s => { LG_SPLITS[s.rest_deal] = {...s, number: q.number}; return `<button type="button" class="lg-link" data-split="${esc(s.rest_deal)}">Как разделился ${esc(s.name)} →</button>`; }).join("");
  return `<dl class="lg-sent">${q.card.map(r => `<dt>${esc(r.label)}</dt><dd>${esc(r.value)}</dd>`).join("")}</dl>
    <div class="lg-box"><b class="lg-title">Что изменилось</b><ul class="lg-changed">${changed.join("")}</ul></div>${links}
    ${q.pending.length ? `<span class="hint">Ещё дозакрываю задачи у ${esc(q.pending.join(", "))}.</span>` : ""}`;
}

function lgShowSplit(s) {
  let box = document.getElementById("lg-split");
  if (!box) {
    box = document.createElement("dialog"); box.id = "lg-split"; box.className = "lg-dialog"; box.setAttribute("aria-labelledby", "lg-split-t");
    document.body.appendChild(box);
  }
  const docs = s.documents.join(", ").toLowerCase();
  const row = (k, v) => v ? `<dt>${k}</dt><dd>${esc(v)}</dd>` : "";
  const part = (cls, doors, tag, stage, request, task) => `<div class="lg-card ${cls}"><div class="lg-card-h"><b>${esc(s.name)} · ${doors} из ${s.total}</b><i>${tag}</i></div><p>Этап: <b>${stage}</b></p><dl>${row("В заявке", request)}${row("Задача", task)}${row("Документы", "те же, без пересчёта")}</dl></div>`;
  box.innerHTML = `<button type="button" class="lg-x lg-close" data-split-close="1" aria-label="Закрыть">×</button>
    <p class="hint">Частичная отгрузка</p><h2 id="lg-split-t">Сделка делится на две, если в машину ушла часть дверей</h2>
    <p>В заявку ${esc(s.number)} из ${esc(s.name)} на ${lgDoors(s.total)} взяли ${s.going}. Часть, которая уехала, идёт дальше по этапам, остаток ждёт следующую машину и при необходимости поделится снова.</p>
    <div class="lg-scheme"><div class="lg-card src"><div class="lg-card-h"><b>${esc(s.name)}</b><span>${lgDoors(s.total)}</span></div><p>Этап: <b>Заявка на логистику</b></p><dl>${row("Номер заказа", s.order && "№ " + s.order)}${row("Менеджер", s.manager)}${row("Объект", s.address)}${row("Документы", docs)}</dl></div>
      <span class="lg-arrow" aria-hidden="true">→</span><div class="lg-parts">${part("go", s.going, "Едет", "Машина и водитель", s.number, s.going_task)}${part("wait", s.rest, "Ждёт", "Заявка на логистику", "— пока нет", s.rest_task)}</div></div>
    <div class="lg-cols"><div class="lg-box"><b class="lg-title">Не меняется</b><ul><li>Номер заказа — один на обе части</li><li>Менеджер, клиент, объект, адрес 2GIS</li><li>Все документы копируются в обе карточки как есть</li><li>Счёт и аванс не пересчитываются и не делятся</li><li>История сделки</li></ul></div>
      <div class="lg-box"><b class="lg-title">Меняется</b><ul><li>В названии появляется «N из M»</li><li>Количество дверей в каждой части</li><li>Этап: ${s.going} идёт дальше, ${s.rest} остаётся на «Заявке на логистику»</li><li>Задачи у каждой части свои</li><li>Ссылка на заявку на логистику — только у уехавшей части</li></ul></div></div>`;
  box.showModal();
}

// «Закрыто автоматически» под делами на «Сегодня».
const autoClosedHTML = list => !list || !list.length ? "" : `<div class="cap">Закрыто автоматически</div><ul class="lg-auto">${list.map(x => `<li><button type="button" data-pid="${x.deal_id}"><s>${esc(x.deal)} · ${esc(x.title)}</s></button></li>`).join("")}</ul>`;

/* ---------- события ---------- */
document.addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.lg) lgAction(b.dataset);
  else if (b.dataset.split && LG_SPLITS[b.dataset.split]) lgShowSplit(LG_SPLITS[b.dataset.split]);
  else if (b.dataset.splitClose) b.closest("dialog").close();
});
// Пока набирают число, карточку не перерисовываем: правим только итог, подпись под строкой и кнопку.
document.addEventListener("input", e => {
  const key = e.target.dataset && e.target.dataset.lgqty;
  if (!key) return;
  const [id, p, r] = key.split(":"), st = LG[id];
  if (!st) return;
  st.points[+p].rows[+r].doors = e.target.value; st.unload = null;
  const card = e.target.closest(".task");
  // Число в одной точке меняет «из N» у того же заказа в других.
  st.points.forEach((point, i) => point.rows.forEach((row, k) => {
    card.querySelector(`[data-rest="${i}:${k}"]`).textContent = lgRestText(st, i, k);
    card.querySelector(`[data-of="${i}:${k}"]`).textContent = "из " + lgFree(st, i, k);
  }));
  const total = card.querySelector(`[data-total="${id}"]`); if (total) total.textContent = lgTotals(st);
});
document.addEventListener("change", e => {
  const ds = e.target.dataset || {};
  if (ds.lgdate) { const st = LG[ds.lgdate]; if (st) { st.date = e.target.value; renderPhone(); } }
  else if (ds.lgfac) {
    const [id, p] = ds.lgfac.split(":"), st = LG[id];
    if (!st) return;
    const point = st.points[+p];
    point.factory = e.target.value;
    lgPrune(st);
    st.adding = null; st.unload = null; renderPhone();
  }
});

/* ---------- перетаскивание: точки погрузки, ЖК внутри точки, порядок разгрузки ---------- */
function lgReorder(list) {
  const st = LG[list.dataset.id];
  if (!st) return;
  const order = [...list.children].filter(x => x.dataset.sortItem !== undefined).map(x => x.dataset.sortItem);
  st.adding = null;
  if (list.dataset.sort === "unload") { st.unload = order; lgCheck(list.dataset.id); return; }
  if (list.dataset.sort === "points") st.points = order.map(i => st.points[+i]);
  else { const point = st.points[+list.dataset.p]; point.rows = order.map(i => point.rows[+i]); }
  st.unload = null; renderPhone();
}
document.addEventListener("pointerdown", e => {
  const grip = e.target.closest("[data-grip]");
  if (!grip) return;
  const item = grip.closest("[data-sort-item]"), list = item.parentElement;
  e.preventDefault();
  item.classList.add("lg-drag");
  const move = ev => {
    const others = [...list.children].filter(x => x !== item && x.dataset.sortItem !== undefined);
    const next = others.find(x => { const b = x.getBoundingClientRect(); return ev.clientY < b.top + b.height / 2; });
    if (next) { if (item.nextElementSibling !== next) list.insertBefore(item, next); }
    else if (list.lastElementChild !== item) list.appendChild(item);
  };
  const up = () => {
    document.removeEventListener("pointermove", move); document.removeEventListener("pointerup", up); document.removeEventListener("pointercancel", up);
    item.classList.remove("lg-drag"); lgReorder(list);
  };
  document.addEventListener("pointermove", move); document.addEventListener("pointerup", up); document.addEventListener("pointercancel", up);
});
document.addEventListener("keydown", e => {
  const grip = e.target.closest && e.target.closest("[data-grip]");
  if (!grip || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
  e.preventDefault();
  const item = grip.closest("[data-sort-item]"), list = item.parentElement;
  const other = e.key === "ArrowUp" ? item.previousElementSibling : item.nextElementSibling;
  if (!other) return;
  list.insertBefore(item, e.key === "ArrowUp" ? other : other.nextElementSibling);
  lgReorder(list);
});
// Менеджер добавил ссылку 2ГИС — строка обновляется сама.
setInterval(() => {
  for (const [id, st] of Object.entries(LG)) if (st.step === 2 && st.check && st.check.missing_gis.length && document.getElementById("t-" + id)) lgCheck(id);
}, 15000);
