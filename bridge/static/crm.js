"use strict";
const $ = (s) => document.querySelector(s),
  main = $("main"),
  dialog = $("dialog");
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const fmt = (n) => Number(n).toLocaleString("ru-RU"),
  num = (v) =>
    Number(
      String(v ?? "")
        .replace(/[\s₸]/g, "")
        .replace(",", "."),
    ) || 0;
const pluralRules = new Intl.PluralRules("ru");
function counted(n, one, few, many) {
  const word = {one, few, many}[pluralRules.select(num(n))] || many;
  return fmt(num(n)) + " " + word;
}
const dealCount = n => counted(n, "сделка", "сделки", "сделок");
const doorCount = (n, tech = false) => tech
  ? counted(n, "техническая дверь", "технические двери", "технических дверей")
  : counted(n, "дверь", "двери", "дверей");
const money = (v) =>
  v === null || v === undefined || v === ""
    ? "—"
    : num(v) >= 1e6
      ? (num(v) / 1e6).toLocaleString("ru-RU", {
          minimumFractionDigits: 1,
          maximumFractionDigits: 2,
        }) + " млн ₸"
      : fmt(num(v)) + " ₸";
const today = () => new Date(Date.now() + 18e6).toISOString().slice(0, 10);
const day = (v) => String(v || "").slice(0, 10),
  date = (v) => (v ? day(v).split("-").reverse().join(".") : "—");
const days = (a, b) =>
  Math.round((Date.parse(day(a)) - Date.parse(day(b))) / 86400000) || 0;
const delay = (n) =>
  n > 0
    ? `<span class="delay">+${n} ${n % 10 === 1 && n % 100 !== 11 ? "день" : n % 10 >= 2 && n % 10 <= 4 && !(n % 100 >= 12 && n % 100 <= 14) ? "дня" : "дней"}</span>`
    : "";
const sum = (a, f) => a.reduce((n, x) => n + num(f(x)), 0),
  unique = (a) => [...new Set(a.filter(Boolean))];
const avatar = (n) => `<span class="avatar">${esc(n?.[0] || "—")}</span>`;
const link = (h, t, cl = "") =>
  `<a class="${cl}" href="${esc(h)}">${esc(t)}</a>`;
const btn = (a, t, k = "", cl = "") =>
  `<button type="button" data-action="${a}" data-key="${esc(k)}" class="${cl}">${esc(t)}</button>`;
const tabs = (a, ls, k) =>
  `<div class="tabs">${ls.map(([id, label]) => btn(a, label, id, id === k ? "active" : "")).join("")}</div>`;
const tiles = (a) =>
  `<div class="tiles">${a.map(([t, n, h, w]) => `<div class="tile ${w ? "warn" : ""}"><small>${esc(t)}</small><strong>${esc(n)}</strong><small>${esc(h)}</small></div>`).join("")}</div>`;
// Storage can be disabled by browser privacy settings. CRM still works without it.
const crmStorage = {
  getItem(key) { try { return window.sessionStorage.getItem(key); } catch { return null; } },
  setItem(key, value) { try { window.sessionStorage.setItem(key, value); } catch {} },
  removeItem(key) { try { window.sessionStorage.removeItem(key); } catch {} },
};
let db,
  deal,
  svc,
  route,
  filters = {},
  chip = 0,
  q = "",
  table = matchMedia("(max-width: 700px)").matches, // на телефоне список читается лучше колонок
  editing = false,
  feed = "Всё",
  panelTab = "",
  expanded = new Set(),
  seq = 0,
  notice;
function toast(t) {
  let el = $("#toast");
  el.textContent = t;
  el.hidden = false;
  clearTimeout(notice);
  notice = setTimeout(() => (el.hidden = true), 5600);
}
function modal(content) {
  $("#modal").innerHTML = content;
  dialog.showModal();
}
$("#close").onclick = () => dialog.close();
async function api(url, body) {
  const stop = new AbortController(),
    timer = setTimeout(() => stop.abort(), 45000);
  const r = await fetch(url, {
    signal: stop.signal,
    cache: "no-store",
    headers: { "X-Entryx": "crm", "Content-Type": "application/json" },
    ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
  }).catch((e) => {
    throw Error(
      e.name === "AbortError"
        ? "Сервер отвечает слишком долго. Повторите через минуту."
        : "Нет связи с сервером",
    );
  });
  clearTimeout(timer);
  const x = await r.json().catch(() => ({}));
  if (r.status === 401)
    location.assign(
      "/login?next=" +
        encodeURIComponent(location.pathname + location.search + location.hash),
    );
  if (r.status === 409 && x.advisory && body && !body.confirm_checks) {
    // Проверка документа рекомендательная: спрашиваем, а не запираем шаг.
    if (confirm(x.detail + "\n\nПроверка рекомендательная. Продолжить без проверки?"))
      return api(url, { ...body, confirm_checks: true });
    throw Error(x.detail);
  }
  if (r.status === 409 && x.signature_review && body && !body.signatures_reviewed) {
    const dialog = document.createElement('dialog');
    dialog.innerHTML = '<form method="dialog"><p></p><label><input type="checkbox" required> Подписи проверил лично</label><div class="row"><button type="button">Отмена</button><button value="yes">Отправить с отметкой</button></div></form>';
    dialog.querySelector('p').textContent = x.detail;
    dialog.querySelector('button[type="button"]').onclick = () => dialog.close();
    document.body.append(dialog);
    const accepted = await new Promise(resolve => {
      dialog.addEventListener('close', () => resolve(dialog.returnValue === 'yes'), {once:true});
      dialog.showModal();
    });
    dialog.remove();
    if (accepted) return api(url, {...body, signatures_reviewed:true});
    throw Error(x.detail);
  }
  if (!r.ok)
    throw Error(
      typeof x.detail === "string"
        ? x.detail
        : x.detail?.[0]?.msg || "Ошибка запроса " + r.status,
    );
  return x;
}
const write = (d, action, extra = {}) =>
  api("/api/crm/" + d.id, {
    stage: d.stage,
    updated: d.updated,
    action,
    ...extra,
  });
function nav(service = false) {
  const name = service
    ? svc.identity.display_name || svc.identity.name
    : db.name;
  return `<nav><a class="brand" href="/app"><b>E</b>ENTRYX</a>${link("/crm", "Сделки", service ? "" : "active")}${link("/service/crm", "Сервис", service ? "active" : "")}${link(service ? "/service#tasks" : "/app", "Задачи " + (service ? "" : sum(db.items, (d) => d.count)))}<input id="search" type="search" value="${esc(q)}" placeholder="${service ? "Поиск по ЖК" : "Сделка, ЖК, заказчик"}     ⌘K"><a href="/service#inbox" ${service ? "" : 'data-action="notices"'} aria-label="Уведомления">${service ? "" : sum(db.items, (d) => d.unread) || ""}<svg width="20" height="20" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.7"><path d="M4 18h16l-2-4V9a6 6 0 0 0-12 0v5zM10 21h4"/></svg></a><a href="/app" title="${esc(name)}">${avatar(name)}</a></nav>`;
}
function applyFilters(rows, choices, selects, search) {
  const base = rows.filter(
    (r) =>
      search(r).toLowerCase().includes(q.toLowerCase()) &&
      selects.every(
        ([k, , fn]) => !filters[k] || [fn(r)].flat().includes(filters[k]),
      ),
  );
  const html = `<div class="tools">${choices.map(([t, f], i) => btn("chip", t + " " + base.filter(f).length, i, i === chip ? "active" : "")).join("")}${selects
    .map(
      ([k, t, f, values]) =>
        `<select aria-label="${t}" data-filter="${k}"><option value="">${t}</option>${unique(
          values || rows.flatMap(f),
        )
          .sort()
          .map(
            (v) =>
              `<option ${filters[k] === v ? "selected" : ""}>${esc(v)}</option>`,
          )
          .join("")}</select>`,
    )
    .join("")}</div>`;
  return [base.filter(choices[chip][1]), html];
}
const all = () => true,
  slow = (d) => d.late > 0;
const phase = (k) =>
  [
    ["Запуск", 4],
    ["Производство", 5],
    ["Отгрузка", 7],
    ["Дорога и приёмка", 10],
    ["Закрытие", 13],
  ].find((a) => a[1] > k)?.[0];
const stage = (k) => db.stages.find((s) => s.key === k),
  conditional = (k) => ["GRANICA", "AVANS_ZAVOD"].includes(k);
function card(d, service) {
  const href = service ? "/service#" + d.id : "#deal/" + d.id;
  return `<a class="card ${slow(d) ? "late" : ""}" href="${esc(href)}" ${service ? "" : 'draggable="true" data-id="' + esc(d.id) + '"'}><div class="spread"><h3>${esc(d.name)}</h3>${delay(d.late)}</div>
 ${service ? `<p class="muted">${esc(d.problem)}</p>` : `<div class="spread"><small>${d.stage === "AVANS_ZAVOD" ? "аванс заводу" : d.doorsCount ? doorCount(d.doorsCount) : "Количество не указано"}</small><b>${money(d.stage === "AVANS_ZAVOD" ? d.factoryAdvanceSum : d.total)}</b></div>`}
 ${d.stage === "IZGOTOVLENIE" ? `<div class="spread"><small>Готовность</small><b>${d.readyDate && d.factoryReadyDate && d.readyDate !== d.factoryReadyDate ? `<s>${esc(date(d.factoryReadyDate))}</s> <span class="danger">${esc(date(d.readyDate))}</span>` : esc(date(d.readyDate || d.factoryReadyDate))}</b></div>` : ""}
 <div class="step"><b>${esc(d.person || "—")}</b>${esc(d.action || d.held || "—")}</div>${service ? "" : `<footer class="spread"><small>Ответственный</small>${esc(d.owner || "—")}</footer>`}</a>`;
}
function columns(stages, items, service = false) {
  const phases = {};
  stages.forEach(({ key, label }, i) => {
    const a = items.filter((d) => d.stage === key),
      p = service ? "" : stages.length === 13 ? phase(i) : "Продажи";
    const small =
      ((!service && !a.length && !key.startsWith("SALES_")) || (service && key === "closed")) &&
      !expanded.has(key);
    const count = `<span class="badge">${a.length}</span>`;
    (phases[p] ??= []).push(
      `<section data-column="${key}" class="column ${small ? "narrow" : ""} ${conditional(key) ? "conditional" : ""}" ${small ? 'tabindex="0" role="button" data-action="expand" data-key="' + key + '"' : ""}>${small ? count + esc(label) : `<div><div class="spread"><h3>${esc(label)}</h3>${count}</div>${service ? "" : a.some(d => d.total != null) ? money(sum(a, (d) => d.total)) : "—"}</div>${a.map((d) => card(d, service)).join("")}${!service && db.create ? btn("newDeal", "+ Сделка", "", "column-add") : ""}`}</section>`,
    );
  });
  return `<div class="scroll"><div class="board ${service ? "service" : ""}">${Object.entries(
    phases,
  )
    .map(
      ([p, cols]) =>
        `<div class="phase"><label>${p}</label>${cols.join("")}</div>`,
    )
    .join("")}</div></div>`;
}
function board() {
  const funnel =
    route === "sales"
      ? db.stages.slice(0, 7)
      : route === "OTLOZHENA" || route === "OTMENENA"
        ? [stage(route)]
        : db.stages.slice(7, 20);
  const list = db.items.filter((d) => funnel.some((s) => s.key === d.stage));
  const [a, tools] = applyFilters(
    list,
    [
      ["Все", all],
      ["Мои", (d) => d.mine],
      ["Ждут меня", (d) => d.count],
      ["Тормозят", slow],
      ["Есть блок", (d) => d.held],
    ],
    [
      ["owner", "Менеджер", (d) => d.owner],
      ["factory", "Завод", (d) => d.factory],
      ["customer", "Заказчик", (d) => d.customerCompany],
      ["our", "Наша ТОО", (d) => d.ourCompany],
    ],
    (d) =>
      [
        d.name,
        d.customerCompany,
        d.id,
        d.orderNumber,
        d.customerContractNumber,
      ].join(" "),
  );
  const work = a.filter(
      (d) => !["OPLACHENO", "OTLOZHENA", "OTMENENA"].includes(d.stage),
    ),
    sign = a.filter((d) => d.sign),
    late = a.filter(slow),
    blocked = a.filter((d) => d.held),
    pay = a.filter((d) => ["NAKLADNYE", "OZHIDAET_OPLATU"].includes(d.stage));
  const count = (ss) =>
    db.items.filter((d) => ss.some((s) => s.key === d.stage)).length;
  main.innerHTML = `<header class="crm-hero">${nav()}<div class="spread crm-title-row"><div class="row"><h1>Сделки</h1><div class="tabs">${link("#sales", "Продажи · " + count(db.stages.slice(0, 7)), route === "sales" ? "active" : "")}${link("#execution", "Исполнение · " + count(db.stages.slice(7, 20)), route === "execution" ? "active" : "")}<span class="muted future-funnel">Монтаж · скоро</span></div></div><div class="row">${db.stages
    .slice(20)
    .map((s) => link("#" + s.key, s.label + " " + count([s]), "muted"))
    .join(
      "",
    )}<div class="tabs">${btn("view", "Канбан", "board", table ? "" : "active")}${btn("view", "Таблица", "table", table ? "active" : "")}</div>${db.create ? btn("newDeal", "Новая сделка", "", "hero-main") : ""}</div></div>
 ${tiles([
   ["В работе", work.length, money(sum(work, (d) => d.total))],
   [
     "Ждут подписи",
     sign.length,
     unique(sign.map((d) => d.person))
       .map((n) => n + " · " + sign.filter((d) => d.person === n).length)
       .join(", "),
   ],
   [
     "Тормозят",
     late.length,
     "в сумме " + counted(sum(late, (d) => d.late), "день", "дня", "дней"),
     true,
   ],
   [
     "Блок",
     blocked.length,
     unique(blocked.map((d) => d.held))
       .join(", ")
       .slice(0, 85),
     true,
   ],
   ["До оплаты", money(sum(pay, (d) => d.total)), dealCount(pay.length)],
 ])}</header><div class="body">${tools}${table || funnel.length === 1 ? `<div class="scroll"><table><tr><th>ЖК</th><th>Этап</th><th>Сумма</th><th>Сейчас на ком</th><th>Ответственный</th></tr>${a.map((d) => `<tr data-go="#deal/${esc(d.id)}"><td>${link("#deal/" + d.id, d.name)} ${delay(d.late)}</td><td>${esc(stage(d.stage).label)}</td><td>${money(d.total)}${d.totalSource ? "<br><small>" + esc(d.totalSource) + "</small>" : ""}</td><td>${esc(d.person)} · ${esc(d.action)}</td><td>${esc(d.owner)}</td></tr>`).join("")}</table></div>` : columns(funnel, a)}</div>`;
}
const chat = (d) =>
  "/app" +
  (d.agent ? "?agent=" + encodeURIComponent(d.agent) : "") +
  "#deal=" +
  encodeURIComponent(d.id);
const doclink = (f) =>
  `<a target="_blank" rel="noopener" href="/files/${encodeURIComponent(f.id)}">▤ ${esc(f.name)}</a>`;
const needs = (t) => t.fields.filter((f) => f.required !== false);
function fields(d) {
  const v = d.values,
    f = d.flags,
    idx = db.stages.findIndex((s) => s.key === d.stage);
  const groups = Object.keys(db.groups).filter((g) =>
    g === "Продажа"
      ? idx < 7
      : g !== "Монтаж" ||
        v.brigadeName ||
        v.brigadeVolume ||
        v.brigadeRate ||
        v.montPrepayDue,
  );
  const groupLabels = {"Объект":"Заказчик и объект", "Завод":"Завод и производство"};
  const required = d.steps
    .filter((t) => !t.done)
    .flatMap((t) => needs(t).map((f) => f.key));
  const allow = d.steps
    .filter((t) => t.mine && !t.done)
    .flatMap((t) => t.fields.map((f) => f.key));
  if (
    f.techDoors &&
    d.steps.some((t) => t.mine && !t.done && t.role === "yulia")
  )
    allow.push("closerColor");
  const combine = [
    ["Контакт заказчика", "salesContactName", "salesContactPhone"],
    ["Договор", "customerContractNumber", "customerContractDate"],
    ["Начальник участка", "siteChiefName", "siteChiefPhone"],
    ["Счёт завода", "invoiceNumber", "factoryBillDate", "factoryBillSum"],
    ["Дверей / позиций", "doorsCount", "positionsCount"],
    ["Готовность по счёту / план", "factoryReadyDate", "readyDate"],
    ["Напоминание заводу", "launchRemindDays", "launchRemindOn"],
    [
      "Плановая выручка, затраты, маржа",
      "salesRevenue",
      "salesCost",
      "salesMargin",
    ],
    ["Аванс заказчика", "customerAdvanceSum", "customerAdvanceDue"],
    ["Оплата после поставки", "paymentDays", "contractPaymentDue"],
    [
      "Счёт заказчику после отгрузки",
      "shipmentCustomerInvoiceNumber",
      "shipmentCustomerInvoiceSum",
    ],
    ["Перевозчик и стоимость", "carrierName", "transportCost"],
    ["Машина, водитель и телефон", "truckNumber", "driverName", "driverPhone"],
    [
      "Откуда / маршрут / груз",
      "pickupAddress",
      "transportRoute",
      "cargoDescription",
    ],
    ["Накладная завода", "waybillNumber", "waybillSum"],
    ["Пункт пропуска и граница", "borderPoint", "borderDate"],
    ["КП и срок действия", "salesOfferDate", "salesOfferValidUntil"],
    ["Последнее касание", "salesLastContact", "salesContactNote"],
  ];
  let future = [],
    shown = new Set(),
    body = "";
  for (const g of groups) {
    let cells = "";
    const groupsShown = new Map();
    for (const [start, keys] of Object.entries(db.groups[g]))
      for (const k of keys.split(" ")) {
        if (
          shown.has(k) ||
          (k === "closerColor" && !f.techDoors) ||
          (k === "advanceCredited" && !v[k]) ||
          (k === "factoryAdvanceSum" && !f.needFactoryAdvance && !v[k])
        )
          continue;
        if (!required.includes(k)) {
          if (+start > idx) {
            future.push(k);
            continue;
          }
          if (!editing && !v[k] && v[k] !== 0) continue;
        }
        shown.add(k);
        const value = v[k] ?? "",
          can = d.manage || allow.includes(k);
        let display = esc(value) || "—";
        if (!editing && /Phone$/.test(k) && value) display = esc(EntryxValidation.phone(value));
        if (!editing && /^\d{4}-\d{2}-\d{2}$/.test(value)) display = esc(date(value));
        if (/Sum$|Cost$|Price$|salesRevenue|salesBudget|brigadeRate/.test(k))
          display = money(value);
        if (k === "objectAddress" && /^https?:\/\//i.test(v.gisLink))
          display += " " + link(v.gisLink, "2ГИС");
        if (k === "customerAdvanceSum" && f.needCustomerAdvance)
          display =
            (num(d.total)
              ? fmt(Math.round((100 * num(value)) / num(d.total))) + "% · "
              : "") +
            display +
            " · " +
            (f.customerAdvancePaid ? "оплачен" : "не оплачен");
        if (k === "sntNumber" && f.sntIssued) display += " · выставлена";
        if (k === "salesMargin" && f.salesNeedsMarginApproval)
          display +=
            " · ниже 10% · " +
            (f.salesMarginApproved ? "согласована" : "на согласовании");
        if (!editing && k === "gisLink" && v.objectAddress) continue;
        if (!editing && k === "registryLink" && /^https?:\/\//i.test(value))
          display = link(value, "Реестр платежей");
        const combo =
          !editing && combine.find(([, ...keys]) => keys.includes(k));
        if (combo) {
          if (k === "salesMargin" && value)
            display = display.replace(esc(value), () => esc(value) + "%");
          if (k === "customerAdvanceDue" && value)
            display = "до " + esc(date(value));
          const [label] = combo;
          if (!groupsShown.has(label)) {
            groupsShown.set(label, []);
            cells += "<!--combine" + combine.indexOf(combo) + "-->";
          }
          groupsShown.get(label).push(display);
          continue;
        }
        cells += `<div><label>${esc(db.fields[k])}</label>${editing && can ? `<input name="${k}" aria-label="${esc(db.fields[k])}" value="${esc(value)}">` : display}</div>`;
      }
    combine.forEach(([label], i) => {
      if (!groupsShown.has(label)) return;
      const content = groupsShown.get(label).join(" · ");
      cells = cells.replace("<!--combine" + i + "-->", () =>
        label === "Напоминание заводу"
          ? `<details><summary>${label}</summary>${content}</details>`
          : `<div><label>${label}</label>${content}</div>`,
      );
    });
    if (
      g === "Деньги" &&
      idx >= 7 &&
      f.needCustomerAdvance &&
      !v.customerAdvanceSum
    )
      cells += `<div><label>Аванс заказчика</label>${f.customerAdvancePaid ? "Оплачен" : "Не оплачен"}</div>`;
    if (g === "Деньги" && idx >= 12)
      cells += `<div><label>Деньги у объекта есть</label>${f.moneyReady ? "Да" : "Нет"}</div>`;
    if (g === "Завод" && idx >= 9)
      cells += `<div><label>Завод требует аванс</label>${f.needFactoryAdvance ? "Да" : "Нет"}</div>`;
    if (g === "Завод" && idx >= 8)
      cells += `<div><label>Тип дверей</label>${esc(d.salesDoorType || (f.techDoors ? "Технические" : "Квартирные"))} · BI-стандарты: ${f.biGroup ? "да" : "нет"}</div>`;
    if (g === "Логистика" && idx >= 16)
      cells += `<div><label>Брак или недостача</label>${f.hasDefect ? link(chat(d), "Рекламация") : "Нет"}</div><div><label>Оригиналы</label>${f.originalsReceived ? "В бухгалтерии" : f.salesPaperOriginals ? "Ожидаются" : "—"}</div>`;
    if (cells) body += `<h3>${esc(groupLabels[g] || g)}</h3><div class="fields">${cells}</div>`;
  }
  return `<section class="box" id="fields"><h2>Данные сделки</h2><form id="edit">${body || "Нет заполненных полей"}${editing ? '<button class="primary">Сохранить</button>' : ""}</form><div class="row">${d.manage || allow.length ? btn("edit", editing ? "Отмена" : "Изменить") : ""}${
    future.length
      ? '<small>Остальные поля появятся на своих этапах.</small>'
      : ""
  }</div></section>`;
}
const documentRow = (label, meta, file, action = "") => `<div class="crm-document-row${file ? "" : " is-pending"}">
  ${file ? `<a href="/files/${encodeURIComponent(file.id)}" title="${esc(file.name)}" target="_blank" rel="noopener">${esc(label)}</a>` : `<span>${esc(label)}</span>`}
  <small>${esc(meta)}${action}</small></div>`;
const documentGroup = (title, rows) => `<section class="crm-document-group"><h3>${esc(title)}</h3>${rows}</section>`;
const shortDocumentDate = value => value ? date(value).slice(0, 5) : "";
const documentTargets = d => d.steps.flatMap((task, i) =>
  task.mine && !task.done ? task.files.map(kind => ({kind, key: i + ":" + kind})) : []);
function documents(d) {
  const visible = d.docs.filter(f => f.kind !== "pto_result");
  const targets = documentTargets(d);
  const used = new Set(),
    expected = new Set(),
    idx = db.stages.findIndex((s) => s.key === d.stage);
  let n = 0,
    m = 0,
    html = "";
  const stages = db.stages.slice(0, Math.min(20, idx + 3));
  const documentStages = idx >= 7 ? [...stages.slice(7), ...stages.slice(0, 7)] : stages;
  for (const s of documentStages) {
    const tasks = d.plan[s.key] || [],
      files = unique(
        tasks.flatMap((t) => [...t.files, ...(t.documents || [])]),
      ).filter(kind => kind !== "pto_result");
    let list = "";
    for (const k of files) {
      if (expected.has(k)) continue;
      const found = visible.filter((f) => f.kind === k);
      if (idx >= 7 && s.key.startsWith("SALES_") && !found.length) continue;
      expected.add(k);
      m++;
      if (found.length) n++;
      const role = (
        tasks.find((t) => t.files.includes(k)) ||
        tasks.find((t) => t.documents?.includes(k))
      )?.role;
      const label = db.types[k] || k;
      const author = key => d.people[key]?.name || db.roles[key]?.person;
      const target = targets.find(t => t.kind === k);
      if (found.length) {
        list += [...found].reverse().map((f, i) => {
          used.add(f.id);
          return documentRow(found.length > 1 ? f.name : label,
            [author(f.role), shortDocumentDate(f.at)].filter(Boolean).join(" · "), f,
            target && i === 0 ? btn("chooseFile", "Заменить", target.key, "crm-document-action") : "");
        }).join("");
      } else {
        list += documentRow(label, ["Ждём", author(role)].filter(Boolean).join(" · "));
      }
    }
    if (list)
      html += documentGroup(s.label, list);
  }
  const other = visible.filter(f => !used.has(f.id)).map(f => documentRow(f.name,
    [d.people[f.role]?.name || db.roles[f.role]?.person, shortDocumentDate(f.at)].filter(Boolean).join(" · "), f)).join("");
  return {count: m ? `${n} из ${m}` : String(visible.length), html: `<section class="crm-documents" aria-label="Документы">
    ${html}${other ? documentGroup("Другие документы", other) : ""}
    ${StepExtras.slot(d.id, "", "documents")}<div id="discussion-docs" class="crm-discussion-files"></div>
    ${!html && !other ? '<p class="muted">По этапам документов пока нет.</p>' : ""}
    ${btn("addDoc", "Добавить файл", "", "crm-document-add")}</section>`};
}
document.addEventListener('click', event => {
  const preview = event.target.closest('[data-offer-preview]');
  if (!preview) return;
  const url = new URL(preview.href);
  url.searchParams.set('preview','true');
  for (const field of ['salesOfferDate', 'salesOfferCompany', 'salesOfferDelivery', 'salesOfferPayment']) {
    const input = preview.closest('[data-task]')?.querySelector(`[data-field="${field}"]`);
    const param = field === 'salesOfferDate' ? 'issued' : field;
    if (input && (param !== 'issued' || input.value)) url.searchParams.set(param, input.value);
    else url.searchParams.delete(param);
  }
  preview.href = url;
});
document.addEventListener('change', event => {
  const field = event.target.dataset.field;
  if (!field) return;
  const task = event.target.closest('[data-task]');
  task?.querySelectorAll('[data-show-when]').forEach(label => {
    if (label.dataset.showWhen === field) label.hidden = event.target.value !== label.dataset.showValue;
  });
});
function task(t, i) {
  const lag = t.done ? 0 : (t.late ?? days(today(), t.due));
  let html = `<div class="tools"><small>Создатель · <b>${esc(t.creatorName || "Не указан")}</b></small>${
    deal.creatorChoices?.length ? btn("editCreator", "Изменить создателя", t.id) : ""
  }</div>`;
  if (!t.done && t.mine) {
    const url =
      "/app?agent=" +
      encodeURIComponent(t.agent) +
      "#deal=" +
      encodeURIComponent(deal.id);
    if (t.salesQuoteProgress) {
      const {accepted, pending} = t.salesQuoteProgress;
      html += `<p><b>Принятые просчёты · ${accepted} из 2</b></p>${pending.map(reason => `<p>${esc(reason)}</p>`).join("")}`;
    }
    if (t.salesComparisonDocs?.length) html += `<div class="row">${t.salesComparisonDocs.map(d =>
      `<a href="/files/${encodeURIComponent(d.id)}" target="_blank" rel="noopener">${esc(d.label)}</a>`).join("")}</div>`;
    if (t.salesOfferReady) html += `<a class="btn" data-offer-preview href="/api/sales/workspace/offer-draft?task_id=${encodeURIComponent(t.id)}&amp;agent=${encodeURIComponent(t.agent)}">Открыть КП</a>`;
    html += t.inputs
      .map((f) => {
        const condition = f.show_when;
        const hidden = condition && t.inputs.find(other => other.key === condition.key)?.value !== condition.value;
        const control = f.choices?.length
          ? `<select data-field="${esc(f.key)}"><option value="">Выберите</option>${f.choices.map((x) => `<option ${f.value === x ? "selected" : ""}>${esc(x)}</option>`).join("")}</select>`
          : `<input data-field="${esc(f.key)}" type="${/Phone$/.test(f.key) ? "tel" : ["date", "number"].includes(f.type) ? f.type : "text"}" value="${esc(/Phone$/.test(f.key) ? EntryxValidation.phone(f.value) : f.value)}" ${/Phone$/.test(f.key) ? "data-phone" : ""} ${f.inline ? 'data-inline="1"' : ""}>`;
        return `<label ${condition ? `data-show-when="${esc(condition.key)}" data-show-value="${esc(condition.value)}"` : ''} ${hidden ? 'hidden' : ''}>${esc(f.label)}${f.required ? " *" : ""}<div class="row">${control}${db.fields[f.key] ? btn("saveField", "Записать", f.key) : ""}</div></label>`;
      })
      .join("");
    html += t.files
      .map(
        (k) =>
          `<label class="drop">${esc(db.types[k] || k)} · Перетащите или выберите файл<input type="file" data-kind="${esc(k)}"></label>` +
          (t.contractDrafts?.[k] ? link('/files/' + encodeURIComponent(t.contractDrafts[k].id), t.contractDrafts[k].name) : ''),
      )
      .join("");
    if (t.files.length) html += StepExtras.slot(deal.id,t.id);
    if (/^П7\/(?:[1-6]|риск)$/.test(t.step_id)) html+=window.p7Block(t.id,t.agent,t.step_id,Object.keys(t.contractDrafts || {}).length === 2);
    html += t.checks
      .map(
        (c) =>
          `<p><label><input type="checkbox" value="${esc(c)}"> ${esc(c)}</label></p>`,
      )
      .join("");
    if (t.options.some((o) => o.reason))
      html += '<textarea placeholder="Комментарий или причина"></textarea>';
    const answerHere = !t.workspace || ["П1/1", "П3/1", "П4/1", "П5/1"].includes(t.step_id);
    html +=
      '<div class="row">' +
      (t.workspace
        ? link(
            "/sales/workspace?agent=" +
              encodeURIComponent(t.agent) +
              "&task_id=" +
              encodeURIComponent(t.id),
            t.step_id === "П3/1" ? "Просчёты заводов" : t.step_id === "П4/1" ? "Изменить в калькуляторе" : "Расчёт сделки",
            "btn",
          )
        : "") +
      (answerHere ? t.options
            .map((o, j) =>
              btn(
                "answer",
                o.sign ? "Подписать ЭЦП" : o.label,
                j,
                j ? "" : "primary",
              ),
            )
            .join("") : "") +
      link(url, "В Entryx AI") +
      "</div>";
  }
  const title = esc(t.compare ? 'Загрузить сверенные спецификации' : t.title);
  const status = t.done ? 'done' : lag > 0 ? 'overdue' : !t.mine && t.blocking ? 'waiting' : 'open';
  const icon = {done:'✓',overdue:'!',waiting:'—',open:''}[status];
  const condition = !t.done && !t.mine && t.person ? 'Отметит ' + t.person : '';
  const deadline = !t.done ? lag > 0 ? 'Просрочено на ' + counted(lag,'день','дня','дней') :
    t.due ? 'до ' + date(t.due).slice(0,5) : '' : '';
  const actionLabel = !t.mine ? 'Подробности' : t.sign ? 'Подписать' : t.files.length ? 'Загрузить' :
    t.fields.length ? 'Указать' : 'Выполнить';
  const content = `<span class="task-state ${status}" aria-hidden="true">${icon}</span><span class="task-description"><b>${title}</b>${deadline ? `<small>${esc(deadline)}</small>` : ""}</span>`;
  const canEdit = !t.done && (t.mine || deal.creatorChoices?.length);
  return `<div class="task-line ${status}" id="task${i}" data-task="${i}">${canEdit ?
    `<details class="task-editor"><summary>${content}<span class="row-action">${esc(condition || actionLabel)}</span></summary><div class="task-controls">${html}</div></details>` :
    `<div class="task-summary">${content}<small>${t.done ? 'Готово' : esc(condition)}</small></div>`}</div>`;
}
function checklist(d) {
  const a = d.steps,
    done = a.filter((t) => t.done && t.blocking).length,
    left = a.filter((t) => !t.done && t.blocking).length + Number(!!d.held);
  return `<section class="box deal-checklist" id="steps"><div class="spread"><h2>Что нужно, чтобы перейти дальше</h2><div class="check-progress"><b>${done} из ${left + done}</b><progress value="${done}" max="${Math.max(1,left + done)}" aria-label="Выполнено обязательных шагов"></progress></div></div>${a.map(task).join("") || '<p class="empty">На этом этапе нет задач.</p>'}${d.held ? `<p class="task-summary"><span class="task-state waiting" aria-hidden="true">—</span><b>${esc(d.held)}</b></p>` : ""}
 <div class="row checklist-actions">${d.next ? `<button class="primary" data-action="advance" ${left ? "disabled" : ""}>${d.stage === "PODPIS" ? "Перенести дальше" : "Перенести в «" + esc(stage(d.next)?.label) + "»"}</button>` : ""}</div></section>`;
}
const participantRoles = d => unique([
    ...Object.keys(d.people),
    ...Object.values(d.plan)
      .flat()
      .map((t) => t.role),
  ]).filter((k) => db.roles[k]);
function participants(d) {
  return `<section class="box" aria-label="Участники">${participantRoles(d)
    .map((k) => {
      const name = d.people[k]?.name || db.roles[k].person,
        t = d.steps.find((t) => !t.done && t.role === k);
      const [color, status] =
        t && t.person === d.person
          ? slow(d)
            ? ["danger", "Тормозит · +" + d.late + " дн."]
            : ["link", "Сейчас на нём · до " + date(t.due)]
          : t
            ? /жд[аё]|ответ|ожида/i.test(t.title)
              ? ["orange", "Ждёт ответа"]
              : ["muted", "Ждёт очереди"]
            : d.people[k]?.done
              ? ["green", "Сделал"]
              : k === "madina" && !d.flags.needFactoryAdvance
                ? ["muted", "Не требуется"]
                : [
                    "muted",
                    (d.plan[d.stage] || []).some((x) => x.role === k)
                      ? "Ждёт очереди"
                      : "Не подключён",
                  ];
      return `<div class="line participant">${avatar(name)} <div><b>${esc(name)}</b><small>${esc(db.roles[k].name)}</small></div><span class="${color}">${esc(status)}</span></div>`;
    })
    .join("")}</section>`;
}
function timeline(d) {
  const entries = d.events
    .filter(e => e.kind !== "pto" && !/smartpto|смарт\s*пто|результат сверки пто/i.test(e.text || ""))
    .map((e) => ({
      ...e,
      type: ["group", "crm"].includes(e.kind) ? "Сообщения" : "Изменения",
    }))
    .concat(d.docs.filter(f => f.kind !== "pto_result").map((f) => ({ ...f, type: "Файлы" })))
    .sort((a, b) => String(b.at || "").localeCompare(a.at || ""));
  return `<section class="box" id="feed"><h2>Лента сделки</h2>${tabs(
    "feed",
    ["Всё", "Сообщения", "Файлы", "Изменения"].map((k) => [k, k]),
    feed,
  )}${entries
    .filter((e) => feed === "Всё" || feed === e.type)
    .map(
      (e) => {
        const [, author, message] = e.type === "Сообщения" ? /^([^:\n]{1,70}):\s*([\s\S]*)$/.exec(e.text) || [] : [];
        return `<div class="line feed-entry ${e.type === "Изменения" ? "muted" : ""}">${author ? avatar(author) : ""}<div>${author ? `<b>${esc(author)}</b> ` : ""}<small>${esc(new Date(e.at).toLocaleString("ru-RU"))}</small><p>${e.type === "Файлы" ? doclink(e) : esc(message || e.text)}</p></div></div>`;
      },
    )
    .join("")}<section class="discussion-panel"><h3>Обсуждения</h3><div id="discussion-list"></div></section><form id="message"><textarea maxlength="4000" placeholder="Сообщение · @имя"></textarea><input type="file" aria-label="Прикрепить файл"><button class="primary">Отправить</button></form></section>`;
}
const detailTabs = [["data","Данные сделки"],["documents","Документы"],["people","Участники"],["feed","Лента сделки"]];
function dealPanels(d) {
  const docs = documents(d);
  const roles = participantRoles(d);
  const people = roles.slice(0,4).map(k => avatar(d.people[k]?.name || db.roles[k].person)).join("");
  const last = d.events.find(e => ["group","crm"].includes(e.kind));
  const lastLabel = last?.at ? [/^([^:\n]{1,70}):/.exec(last.text)?.[1],
    new Date(last.at).toLocaleTimeString("ru-RU",{hour:"2-digit",minute:"2-digit"})].filter(Boolean).join(" · ") : "";
  const hint = {documents:esc(docs.count),people:`<span class="avatar-stack">${people}</span> ${roles.length}`,
    feed:[esc(lastLabel),d.unread ? `<span id="feed-unread" class="badge">${d.unread}</span>` : ""].join("")};
  return `<aside class="detail-rail">${detailTabs.map(([id,label]) =>
    `<button class="detail-shortcut" type="button" data-action="panel" data-key="${id}"><b>${label}</b><span class="detail-hint">${hint[id] || ""}</span><span aria-hidden="true">›</span></button>`).join("")}</aside>
    <dialog id="detail-sheet" aria-label="Подробности сделки"><div class="detail-sheet-inner"><header class="sheet-header">
      <div class="sheet-tabs" role="tablist">${detailTabs.map(([id,label]) =>
        `<button type="button" role="tab" id="sheet-tab-${id}" aria-controls="sheet-${id}" data-action="panel" data-key="${id}">${id==="feed" ? "Лента" : label}</button>`).join("")}</div>
      <button type="button" class="sheet-close" data-action="closePanel" aria-label="Закрыть">×</button></header>
      <div class="sheet-scroll">${[[ "data",fields(d)],["documents",docs.html],["people",participants(d)],["feed",timeline(d)]].map(([id,html]) =>
        `<div role="tabpanel" id="sheet-${id}" aria-labelledby="sheet-tab-${id}" hidden>${html}</div>`).join("")}</div></div></dialog>`;
}
async function compare(d) {
  const el = $("#comparison");
  if (!el) return;
  const pending = el
    .closest("[data-task]")
    .querySelector('[data-action=answer][data-key="0"]');
  if (pending) pending.disabled = true;
  try {
    const r = await api("/api/crm/" + d.id + "/comparison");
    if (!el.isConnected) return;
    const rows = r.rows || [],
      canAct = d.steps.some((t) => t.id === r.task && t.mine && !t.done);
    const report = r.report;
    el.className = r.status === "running" ? "running" : "";
    const approve = el
      .closest("[data-task]")
      .querySelector('[data-action=answer][data-key="0"]');
    if (approve)
      approve.disabled =
        !["done", "manual"].includes(r.status) ||
        rows.some((x) => !r.accepted?.includes(x.key));
    el.dataset.run = r.run || "";
    el.innerHTML = `<p>${esc(r.status === "running" ? "СмартПТО сверяет документы…" : r.status === "manual" ? "Выбрана ручная сверка." : r.note || "Выберите способ сверки")} ${esc(r.warning)}</p>${r.established === false ? '<p class="danger">Сопоставление не подтверждено. Требуется ручная проверка.</p>' : ""}
 ${rows.length ? `<div class="scroll"><table><tr><th>Позиция</th><th>Заказчик</th><th>Завод</th><th>Решение</th></tr>${rows.map((x) => `<tr><td>${esc(x.label)} · ${esc(x.field)}</td><td>${esc(x.spec ?? "—")}</td><td>${esc(x.factory ?? "—")}</td><td>${r.accepted?.includes(x.key) ? "✓ Принято" : canAct ? btn("returnDiff", "Вернуть заводу", x.key) + btn("accept", "Принять", x.key) : "На рассмотрении"}</td></tr>`).join("")}</table></div>` : ""}
 ${r.total ? "Совпало " + r.matched + " из " + r.total + " · " : ""}${report ? doclink(report) : ""} ${btn("ask", "Спросить @менеджера")}`;
    if (d.steps.some((t) => t.compare && t.mine && !t.done)) {
      el.insertAdjacentHTML(
        "beforeend",
        (r.status === "running" ? "" : btn("startCompare", "Сверить через СмартПТО")) + btn("manualCompare", "Сверю сам"),
      );
    }
    if (r.status === "running")
      setTimeout(() => {
        if (el.isConnected) compare(d);
      }, 5000);
  } catch (e) {
    el.className = "danger";
    el.textContent = e.message;
    if (pending) pending.disabled = false;
  }
}
function detail(d) {
  const sales = d.stage.startsWith("SALES_"),
    ss = sales ? db.stages.slice(0, 7) : db.stages.slice(7, 20),
    i = ss.findIndex((s) => s.key === d.stage),
    s = stage(d.stage);
  const next =
    d.stage === "PODPIS"
      ? "Аванс заводу или изготовление"
      : d.next
        ? stage(d.next)?.label +
          " · " +
          unique(
            (d.plan[d.next] || []).map(
              (t) => d.people[t.role]?.name || db.roles[t.role]?.person,
            ),
          ).join(" → ")
        : "—";
  const sub = [
    d.doorsCount
      ? doorCount(d.doorsCount, d.flags.techDoors)
      : "",
    d.factory,
    d.values.objectAddress,
  ]
    .filter(Boolean)
    .join(" · ");
  main.innerHTML = `<header class="crm-hero">${nav()}<div class="muted breadcrumbs">${link(sales ? "#sales" : "#execution", "Сделки")} › ${sales ? "Продажи" : "Исполнение"} › ${esc(d.name)}</div><div class="spread crm-title-row"><div><h1>${esc(d.name)}</h1><span class="muted">${esc(sub)}</span></div><div class="row deal-hero-actions"><div><small>${d.totalSource === "По акту" ? "Сумма по акту" : "Сумма договора"}</small><h2>${d.total == null ? '—' : fmt(num(d.total)) + ' ₸'}</h2></div>${link(chat(d), "Открыть в Entryx AI", "ghost")}<button type="button" class="ghost" data-action="menu" aria-label="Действия со сделкой">⋯</button></div></div></header>
 <div class="body"><section class="strip ${slow(d) ? "late" : ""}"><div><label>Этап</label><b>${esc(s.label)}</b> ${i >= 0 ? "· " + (i + 1) + " из " + ss.length : ""}</div><div><label>Сейчас на ком</label>${avatar(d.person)} ${esc(d.person || "—")} · ${esc(d.action)}</div><div class="${slow(d) ? "danger" : ""}"><label>Срок</label>${d.due ? "до " + esc(date(d.due)) : "—"} ${delay(d.late) || (s.days && d.start ? "· день " + (1 + Math.max(0, days(today(), d.start))) + " из " + s.days : "")}</div><div><label>Дальше</label>${esc(next)}</div>${btn("stages", "Все этапы ▾")}</section>
 <div id="stages" hidden><div class="tags box">${ss.map((v, j) => `<span class="${j < i ? "past" : j === i ? "primary" : ""} ${conditional(v.key) ? "conditional" : ""}">${esc(v.label)}${conditional(v.key) ? " · если нужно" : ""}</span>`).join("")}</div></div>
 ${slow(d) ? `<div class="alert"><h2>Сделка тормозит ${delay(d.late)}</h2><p>${esc(d.held || d.action)}</p><div class="row">${btn("remind", "Напомнить @" + d.person)}${btn("history", "Написать в ленту")}</div></div>` : ""}
 <div class="grid deal-grid">${checklist(d)}${dealPanels(d)}</div></div>`;
  const sheet = $("#detail-sheet");
  sheet.addEventListener("click", event => { if (event.target === sheet) closePanel(); });
  sheet.addEventListener("close", () => { if (sheet.isConnected) panelTab = ""; });
  if (panelTab) openPanel(panelTab, {restore:true});
}
const serviceMode = location.pathname === "/service/crm";
async function loadService() {
  const config = await api("/api/service/config"),
    size = 50,
    requestPage = (offset) =>
      api(`/api/service/requests?status=all&limit=${size}&offset=${offset}`),
    first = await requestPage(0),
    items = [...first.items];
  // Заявок сотни: следующие страницы берём пачками по 6, а не по одной.
  for (let more = first.has_more, offset = size; more; offset += 6 * size) {
    const pages = await Promise.all(
      [0, 1, 2, 3, 4, 5].map((i) => requestPage(offset + i * size)),
    );
    for (const page of pages) items.push(...page.items);
    more = pages.every((page) => page.has_more);
  }
  const objects =
    route === "objects"
      ? (await api("/api/service/business/objects")).items
      : [];
  const identity = config.identity;
  const rows = items
    .filter((r) => r.status !== "cancelled")
    .map((r) => {
      const v = r.service || {},
        phase = r.status === "closed" ? "closed" : v.phase || "new",
        key = ["assigned", "working", "completed", "closed"].includes(phase)
          ? phase
          : phase === "problem"
            ? "working"
            : "new";
      const name = r.complex?.name || r.address || "—",
        who = ["new", "completed"].includes(key)
          ? identity.role === "lead"
            ? identity.name
            : "Руководитель сервиса"
          : v.assignee_name;
      const action = {
        new: "распределить",
        assigned:
          "выезд " +
          (v.visit_at
            ? new Date(v.visit_at).toLocaleString("ru-RU", {
                timeZone: "Asia/Almaty",
              })
            : "—"),
        working: "выполнить и загрузить фото",
        completed: "принять или вернуть",
        closed: "закрыта",
      }[key];
      return {
        ...r,
        stage: key,
        complexName: name,
        name:
          name + (r.apartment?.number ? " · кв. " + r.apartment.number : ""),
        person: who,
        action,
        mine:
          who === identity.name ||
          (!!v.assignee_id && v.assignee_id === identity.profile_id),
        late:
          key === "closed"
            ? 0
            : Math.max(
                0,
                days(
                  today(),
                  r.contract?.due_date ||
                    v.due_date ||
                    r.due_date ||
                    v.visit_at,
                ),
              ),
        defect:
          r.contract?.defect ||
          r.work_type ||
          (r.is_factory_defect ? "Заводской брак" : ""),
      };
    });
  return { identity, rows, objects, readOnly: config.read_only };
}
const periods = ["За месяц", "За квартал", "За год"];
const period = (r) =>
  !filters.period ||
  day(r.created_at) >=
    {
      [periods[0]]: today().slice(0, 7) + "-01",
      [periods[1]]:
        today().slice(0, 4) +
        "-" +
        String(1 + 3 * Math.floor((+today().slice(5, 7) - 1) / 3)).padStart(
          2,
          "0",
        ) +
        "-01",
      [periods[2]]: today().slice(0, 4) + "-01-01",
    }[filters.period];
const periodSelect = ["period", "Период", () => filters.period, periods];
function serviceHeader(stats) {
  return `<header>${nav(true)}<div class="spread"><div class="row"><h1>Сервис</h1><div class="tabs">${link("#service", "Воронка заявок", route === "service" ? "active" : "")}${svc.identity.role === "lead" ? link("#objects", "Объекты и гарантия", route === "objects" ? "active" : "") : ""}</div></div>${svc.identity.role === "lead" && !svc.readOnly ? btn("newRequest", "＋ Новая заявка", "", "btn") : ""}</div>${tiles(stats)}</header>`;
}
function service() {
  const [a, tools] = applyFilters(
    svc.rows.filter(period),
    [
      ["Все", all],
      ["Мои", (r) => r.mine],
      ["Тормозят", slow],
    ],
    [
      periodSelect,
      ["object", "ЖК", (r) => r.complexName],
      ["person", "Ответственный", (r) => r.person],
      ["defect", "Вид дефекта", (r) => r.defect],
    ],
    (r) => r.name + " " + r.problem,
  );
  const open = a.filter((r) => r.stage !== "closed"),
    late = a.filter(slow),
    closed = a.filter(
      (r) =>
        r.stage === "closed" &&
        day(r.closed_at).startsWith(today().slice(0, 7)),
    );
  const ss = Object.entries({
    new: "Приём заявки",
    assigned: "Назначена ответственному",
    working: "Выполнение и фотоотчёт",
    completed: "Принятие руководителем",
    closed: "Закрыта",
  }).map(([key, label]) => ({ key, label }));
  main.innerHTML =
    serviceHeader([
      ["Открыто", open.length, "заявок в работе"],
      [
        "Приём",
        a.filter((r) => r.stage === "new").length,
        "ждут распределения",
      ],
      [
        "Тормозят",
        late.length,
        "в сумме " + sum(late, (r) => r.late) + " дней",
        true,
      ],
      [
        "Ждут принятия",
        a.filter((r) => r.stage === "completed").length,
        "у руководителя",
      ],
      [
        "Закрыто за месяц",
        closed.length,
        closed.length
          ? "в среднем " +
            (
              sum(closed, (r) => days(r.closed_at, r.created_at)) /
              closed.length
            ).toFixed(1) +
            " дн."
          : "—",
      ],
    ]) + `<div class="body">${tools}${columns(ss, a, true)}</div>`;
}
function objects() {
  const rows = svc.objects.map((o) => {
    const items = svc.rows.filter((r) =>
        r.contract?.object_id || r.complex_id || r.complex?.id
          ? (r.contract?.object_id || r.complex_id || r.complex.id) === o.id
          : r.complexName === o.name,
      ),
      start = o.warranty_start || o.handover_date;
    const left = o.warranty_end ? days(o.warranty_end, today()) : null,
      total = days(o.warranty_end, start);
    return {
      ...o,
      left,
      total,
      active: left !== null && left >= 0 && (!start || start <= today()),
      doors: o.doors || [],
      locks: o.locks || [],
      open: items.filter((r) => r.stage !== "closed").length,
      count: items.filter(period).length,
      late: items.filter(slow).length,
    };
  });
  const monthsAway = (n) => {
    const d = new Date(today() + "T00:00:00Z"),
      date = d.getUTCDate();
    d.setUTCDate(1);
    d.setUTCMonth(d.getUTCMonth() + n);
    const max = new Date(
      Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0),
    ).getUTCDate();
    d.setUTCDate(Math.min(date, max));
    return day(d.toISOString());
  };
  const ending = (o) => o.active && o.warranty_end <= monthsAway(3);
  const [a, tools] = applyFilters(
    rows,
    [
      ["Все ЖК", all],
      ["Гарантия заканчивается", ending],
      ["Есть открытые заявки", (o) => o.open],
      ["Тормозят", slow],
    ],
    [
      periodSelect,
      ["door", "Модель двери", (o) => o.doors.map((x) => x.model)],
      ["lock", "Модель замка", (o) => o.locks.map((x) => x.model)],
    ],
    (o) => o.name,
  );
  const active = a.filter((o) => o.active),
    products = (xs) =>
      xs
        .map((x) =>
          esc(
            [x.model, x.type, x.quantity + " шт."].filter(Boolean).join(" · "),
          ),
        )
        .join("<br>") || "—";
  main.innerHTML =
    serviceHeader([
      ["ЖК на гарантии", active.length, "из " + a.length],
      [
        "Дверей на гарантии",
        active.some((o) => o.doors.length)
          ? sum(active, (o) => sum(o.doors, (x) => x.quantity))
          : "—",
        "технических и межкомнатных",
      ],
      [
        "Заканчивается за 3 месяца",
        a.filter(ending).length,
        a
          .filter(ending)
          .map((o) => o.name)
          .join(", "),
      ],
      [
        "Заявок за период",
        sum(a, (o) => o.count),
        filters.period || "всё время",
      ],
      ["Дольше срока", sum(a, (o) => o.late), "открытых заявок", true],
    ]) +
    `<div class="body">${tools}<div class="scroll"><table><tr>${["ЖК", "Двери", "Замки", "Дата сдачи", "Гарантия", "Открыто", "Всего за период", "Дольше срока"].map((t) => "<th>" + t + "</th>").join("")}</tr>${a.map((o) => `<tr data-go="#service/${encodeURIComponent(o.name)}"><td>${link("#service/" + encodeURIComponent(o.name), o.name, "link")}</td><td>${products(o.doors)}</td><td>${products(o.locks)}</td><td>${esc(date(o.handover_date))}</td><td class="${o.warranty_end && o.warranty_end <= monthsAway(3) ? "danger" : o.warranty_end && o.warranty_end <= monthsAway(6) ? "orange" : ""}">${o.left === null ? "—" : (o.total ? Math.round(o.total / 30.44) + " мес · " : "") + (o.left < 0 ? "истекла" : "осталось " + Math.ceil(o.left / 30.44) + " мес") + `<div style="height:5px;background:#edf0f6"><div style="background:currentColor;height:5px;width:${Math.min(100, Math.max(0, (100 * o.left) / (o.total || 1)))}%"></div></div>`}</td><td>${o.open}</td><td>${o.count}</td><td>${o.late}</td></tr>`).join("")}</table></div></div>`;
}
function draw() {
  main.classList.toggle("crm-native", !serviceMode);
  if (serviceMode) route === "objects" ? objects() : service();
  else if (deal) detail(deal);
  else board();
  if (serviceMode) layout.render();
  window.crmAgentRefresh?.();
  if (deal && !serviceMode) {
    StepExtras.refresh(deal.id);
    window.Discussions?.crm(deal.id);
  }
  if (deal && crmStorage.getItem("crmFeed") === deal.id) {
    crmStorage.removeItem("crmFeed");
    focusFeed();
  }
}
async function load(reset = true) {
  const id = ++seq,
    [path, key] = location.hash.slice(1).split("/");
  route = serviceMode
    ? path === "objects"
      ? "objects"
      : "service"
    : path || "sales";
  if (reset) {
    chip = 0;
    q = crmStorage.getItem("crmSearch") || "";
    crmStorage.removeItem("crmSearch");
    editing = false;
    panelTab = "";
    filters = {};
    feed = "Всё";
    window.scrollTo(0, 0);
    if (serviceMode && key) filters.object = decodeURIComponent(key);
  }
  try {
    if (serviceMode) {
      const result = await loadService();
      if (id !== seq) return;
      svc = result;
    } else {
      const [data, d] = await Promise.all([
        api("/api/crm"),
        path === "deal" && key
          ? api("/api/crm/" + encodeURIComponent(key))
          : null,
      ]);
      if (id !== seq) return;
      db = data;
      deal = d;
      for (const r of [...db.items, ...(d ? [d] : [])])
        r.late ??= Math.max(0, days(today(), r.due));
    }
    draw();
  } catch (e) {
    if (id === seq)
      main.innerHTML = `<section class="box"><h2>${esc(e.message)}</h2>${link("/app", "В приложение")} · ${btn("retry", "Повторить")}</section>`;
  }
}
function openPanel(key, {restore = false} = {}) {
  const sheet = $("#detail-sheet");
  if (!sheet || !detailTabs.some(([id]) => id === key)) return;
  const sameTab = panelTab === key;
  panelTab = key;
  for (const [id] of detailTabs) {
    const selected = key === id;
    sheet.querySelector("#sheet-" + id).hidden = !selected;
    const tab = sheet.querySelector("#sheet-tab-" + id);
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
  }
  if (!sheet.open) sheet.showModal();
  if (!restore || !sameTab) sheet.querySelector(".sheet-scroll").scrollTop = 0;
  if (!restore) sheet.querySelector("#sheet-tab-" + key).focus();
  if (key === "feed" && deal.unread && deal.events.length) {
    const opened = deal;
    write(opened, "read", {last: opened.events[0].id}).then(() => {
      opened.unread = 0;
      const row = db.items.find(r => r.id === opened.id);
      if (row) { row.unread = 0; row.notifications = []; }
      if (deal === opened) $("#feed-unread")?.remove();
    }).catch(fail);
  }
}
function closePanel() {
  $("#detail-sheet")?.close();
}
function focusFeed(text = "") {
  openPanel("feed");
  const area = $("#message textarea");
  if (!area) return;
  if (text) area.value = text;
  area.focus();
}
async function fileData(file, kind) {
  if (file.size > 25 * 1024 * 1024) throw Error("Файл больше 25 МБ");
  const data = await new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result.split(",")[1]);
    r.onerror = () => reject(Error("Ошибка чтения"));
    r.readAsDataURL(file);
  });
  return { kind, data, name: file.name };
}
async function answer(t, box, j) {
  const o = t.options[j],
    files = [];
  EntryxValidation.clear(box);
  const reasonInput = box.querySelector("textarea");
  const issues = [];
  if (o.reason && !reasonInput?.value.trim()) issues.push([reasonInput, "Укажите причину."]);
  for (const el of box.querySelectorAll("[data-field]")) {
    const field = t.inputs.find(item => item.key === el.dataset.field);
    if (!el.value.trim() && (el.hasAttribute("data-inline") && t.compare && j === 0 ||
        o.save && field?.required && !field.value)) issues.push([el, "Заполните это поле."]);
    else if (el.hasAttribute("data-phone") && EntryxValidation.phoneError(el.value)) issues.push([el, EntryxValidation.phoneError(el.value)]);
  }
  if (EntryxValidation.show(issues)) return;
  for (const el of box.querySelectorAll("[data-kind]"))
    if (el.files[0] && o.files.includes(el.dataset.kind))
      files.push(await fileData(el.files[0], el.dataset.kind));
  const fields = Object.fromEntries(
    [...box.querySelectorAll("[data-field]")].map((el) => [
      el.dataset.field,
      el.value,
    ]),
  );
  const checks = [...box.querySelectorAll(":checked")].map((el) => el.value);
  if (t.compare && j === 0) {
    if ($("#comparison")?.classList.contains("running"))
      throw Error("Дождитесь окончания сверки");
    if (
      $("#comparison .danger") &&
      !confirm(
        "Сопоставление не подтверждено. Вы проверили обе спецификации вручную?",
      )
    )
      return;
    const extra = {};
    for (const el of box.querySelectorAll("[data-inline]")) {
      if (!el.value.trim())
        throw Error("Заполните " + db.fields[el.dataset.field]);
      if (deal.values[el.dataset.field] !== el.value)
        extra[el.dataset.field] = el.value;
    }
    if (
      deal.flags.biGroup &&
      !checks.includes("Сверено со стандартами BI Group")
    )
      throw Error("Проверьте стандарты BI Group");
    if (Object.keys(extra).length) await write(deal, "edit", { fields: extra });
  }
  const reason = box.querySelector("textarea")?.value || "";
  if (o.reason && !reason.trim()) throw Error("Укажите причину");
  if ((o.reason || o.sign) && !confirm(o.label + "?")) return;
  const signatures = o.sign ? await signDocuments(t) : undefined;
  const sendAnswer = () => api("/api/answer", {
    signatures,
    task_id: t.id,
    agent: t.agent,
    opt: j,
    files,
    fields,
    checks,
    reason,
  });
  let r;
  try { r = await sendAnswer(); } catch(e) {
    if(t.step_id !== "П7/5" || !(e instanceof TypeError || /50[234]/.test(e.message))) throw e;
    await new Promise(resolve=>setTimeout(resolve,1200));
    r = await sendAnswer();
  }
  await load(false);
  toast(r.reply || "Ответ принят");
}
async function requestForm() {
  let list = [],
    items;
  do {
    ({ items } = await api(
      "/api/service/catalog/complexes?offset=" + list.length,
    ));
    list.push(...items);
  } while (items.length === 50);
  modal(
    `<h2>Новая заявка</h2><form id="newRequest"><input type="hidden" name="id" value="${crypto.randomUUID()}"><select name="complex_id" required><option value="">ЖК</option>${list.map((o) => `<option value="${esc(o.id)}">${esc(o.name)}</option>`).join("")}</select><input name="apartment_number" placeholder="Квартира" required><select name="type"><option value="warranty">Гарантия</option><option value="paid">Платная</option></select><textarea name="problem" placeholder="Описание дефекта" required></textarea><button class="primary">Создать заявку</button></form>`,
  );
}
async function action(b) {
  const a = b.dataset.action,
    k = b.dataset.key;
  if (a === "editCreator") {
    const t = deal.steps.find((s) => s.id === k);
    if (!t || !deal.creatorChoices) return;
    const options = deal.creatorChoices.map((p) =>
      `<option value="${esc(p.login)}"${p.login === t.creatorLogin ? " disabled" : ""}>${esc(p.name)} · ${esc(p.login)}</option>`
    ).join("");
    return modal(`<h2>Изменить создателя</h2><p>${esc(t.title)}</p>
      <p>Сейчас · ${esc(t.creatorName)}</p>
      <form id="changeCreator" data-task-id="${esc(t.id)}" data-deal-id="${esc(deal.id)}" data-revision="${t.creatorRevision}">
        <label>Новый создатель<select name="creator" required><option value="">Выберите сотрудника</option>${options}</select></label>
        <p>Исполнитель и права доступа останутся прежними.</p>
        <button class="primary" type="submit">Сохранить</button>
      </form>`);
  }
  if (a === "openNotice") {
    dialog.close();
    if (deal?.id === k) focusFeed();
    else {
      crmStorage.setItem("crmFeed", k);
      location.hash = "deal/" + k;
    }
    return;
  }
  if (a === "notices") {
    db = await api("/api/crm");
    return modal(
      "<h2>Уведомления</h2>" +
        (db.items
          .filter((d) => d.unread)
          .map(
            (d) =>
              '<p class="line">' +
              btn("openNotice", d.name + " · " + d.unread, d.id, "link") +
              d.notifications.map((n) => "<br>" + esc(n.text)).join("") +
              "</p>",
          )
          .join("") || "<p>Новых сообщений нет</p>") +
        link("/app#inbox", "Все уведомления Entryx AI", "link"),
    );
  }
  if (a === "retry") return load();
  if (a === "chip") {
    chip = +k;
    draw();
    return;
  }
  if (a === "newDeal") {
    window.crmNewDeal();
    return;
  }
  if (a === "view") {
    table = k ? k === "table" : !table;
    draw();
    return;
  }
  if (a === "newRequest") return requestForm();
  if (a === "expand") {
    const x = $(".scroll").scrollLeft;
    expanded.add(k);
    draw();
    $(".scroll").scrollLeft = x;
    return;
  }
  if (a === "stages") {
    $("#stages").hidden = !$("#stages").hidden;
    b.setAttribute("aria-expanded", String(!$("#stages").hidden));
    return;
  }
  if (a === "panel") return openPanel(k);
  if (a === "closePanel") return closePanel();
  if (a === "edit") {
    editing = !editing;
    $("#fields").outerHTML = fields(deal);
    return;
  }
  if (a === "menu")
    return modal(
      `<h2>${esc(deal.name)}</h2><div class="tools">${deal.manage ? btn("OTLOZHENA", "Отложить") + btn("OTMENENA", "Отменить сделку") : ""}${deal.admin ? btn("delete", "Удалить сделку", "", "danger") : ""}${btn("history", "История")}</div>`,
    );
  if (a === "history" || a === "ask") {
    dialog.close();
    focusFeed(a === "ask" ? "@" + (deal.owner || "менеджер") + " " : "");
    return;
  }
  if (a === "feed") {
    const text = $("#message textarea").value,
      attachments = $("#message input").files;
    feed = k;
    $("#feed").outerHTML = timeline(deal);
    window.Discussions?.crm(deal.id);
    $("#message input").files = attachments;
    focusFeed(text);
    return;
  }
  if (a === "addDoc") {
    const selectedDeal = deal;
    const choices = documentTargets(deal)
      .filter(({kind}) => !deal.docs.some(f => f.kind === kind))
      .map(({kind, key}) => btn("chooseFile", db.types[kind] || kind, key))
      .join("");
    const extra = (await StepExtras.targets(deal.id)).map(t => btn("addStepFile", t.title, t.id)).join("");
    if (deal !== selectedDeal || !$("#detail-sheet")?.open) return;
    return modal(
      '<h2>Документы этапа</h2><div class="tools">' +
        (choices || "Нет доступных пунктов загрузки") +
        btn("history", "Прикрепить в ленту") +
        "</div>" + (extra ? '<h3>Дополнительный файл к шагу</h3><div class="tools">' + extra + "</div>" : ""),
    );
  }
  if (a === "addStepFile") {
    dialog.close();
    return StepExtras.openAdd(deal.id, k);
  }
  if (a === "chooseFile") {
    const [i, kind] = k.split(":");
    const task = $("#task" + i);
    const input = [...(task?.querySelectorAll("[data-kind]") || [])].find(
      (x) => x.dataset.kind === kind,
    );
    if (!input) throw Error("Файл можно загрузить только в доступной задаче");
    if (dialog.open) dialog.close();
    closePanel();
    task.querySelector(".task-editor").open = true;
    input.scrollIntoView({ block: "center" });
    input.click();
    return;
  }
  if (a === "startCompare" || a === "manualCompare") {
    const task = deal.steps.find((t) => t.compare && t.mine && !t.done);
    await api("/api/pto", { task_id: task.id, agent: task.agent, mode: a === "manualCompare" ? "manual" : "smart" });
    return compare(deal);
  }
  if (a === "accept") {
    await write(deal, "accept", { item: k, run: $("#comparison").dataset.run });
    return compare(deal);
  }
  if (a === "returnDiff") {
    const box = b.closest("[data-task]"),
      area = box.querySelector("textarea"),
      [label, spec, factory] = [...b.closest("tr").cells].map(
        (el) => el.innerText,
      );
    area.value +=
      (area.value ? "\n" : "") +
      label +
      " — по спецификации " +
      spec +
      ", у завода " +
      factory +
      ". Просим исправить.";
    area.focus();
    toast("Проверьте текст и отправьте комментарии заводу");
    return;
  }
  if (a === "answer") {
    const box = b.closest("[data-task]");
    return answer(deal.steps[box.dataset.task], box, +k);
  }
  if (a === "saveField") {
    const el = b.previousElementSibling;
    await write(deal, "edit", { fields: { [k]: el.value } });
    deal.values[k] = el.value;
    $("#fields").outerHTML = fields(deal);
    toast("Записано");
    const fresh = await api("/api/crm/" + deal.id);
    if (fresh.stage !== deal.stage) return load(false);
    deal.updated = fresh.updated;
    return;
  }
  if (a === "delete") {
    if (!confirm("Удалить сделку «" + deal.name + "»? Она уйдёт из CRM и из списков сотрудников. Запись можно вернуть из корзины Twenty.")) return;
    await write(deal, "delete");
    dialog.close();
    location.hash = "";
    return load(false);
  }
  if (a === "remind") {
    await write(deal, "remind");
    toast("Напоминание добавлено в ленту. Кому: " + deal.person);
  } else if (a === "advance") await write(deal, a, { target: deal.next });
  else if (["OTLOZHENA", "OTMENENA"].includes(a)) {
    if (!confirm("Перевести в «" + stage(a).label + "»?")) return;
    await write(deal, a);
    dialog.close();
    location.hash = a;
    return;
  } else return;
  await load(false);
}
function fail(e) {
  if (dialog.open) {
    let p = $("#modal .error");
    if (!p) {
      p = document.createElement("p");
      p.className = "error danger";
      $("#modal").append(p);
    }
    p.textContent = e.message;
  } else toast(e.message);
}
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-action]");
  if (!b) {
    const tr = e.target.closest("[data-go]");
    if (tr) {
      e.preventDefault();
      location.assign(tr.dataset.go);
    }
    return;
  }
  e.preventDefault();
  if (b.disabled) return;
  if (b.dataset.action === "panel") return openPanel(b.dataset.key);
  b.disabled = true;
  try {
    await action(b);
  } catch (err) {
    fail(err);
  } finally {
    b.disabled = false;
  }
});
document.addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target,
    submit = f.querySelector("button");
  if (submit.disabled) return;
  submit.disabled = true;
  try {
    const values = Object.fromEntries(new FormData(f));
    if (f.id === "changeCreator") {
      if (deal?.id !== f.dataset.dealId) throw Error("Сделка изменилась. Откройте задачу заново.");
      await write(deal, "creator", {
        task: f.dataset.taskId, revision: Number(f.dataset.revision), creator: values.creator,
      });
      dialog.close();
      await load(false);
      toast("Создатель изменён");
      return;
    }
    if (f.getAttribute("id") === "newRequest") {
      const r = await api("/api/service/requests", {
        kind: "apartment",
        ...values,
      });
      dialog.close();
      location.href = "/service#" + encodeURIComponent(r.id || values.id);
      return;
    }
    if (f.id === "edit") {
      const changed = Object.fromEntries(
        Object.entries(values).filter(
          ([k, v]) => v !== String(deal.values[k] ?? ""),
        ),
      );
      if (Object.keys(changed).length)
        await write(deal, "edit", { fields: changed });
      editing = false;
    } else if (f.id === "message") {
      const text = f.querySelector("textarea").value.trim(),
        file = f.querySelector("input").files[0];
      if (file) {
        await api("/api/docs", {
          agent: deal.agent,
          deal_id: deal.id,
          files: [await fileData(file, "other")],
        });
        f.querySelector("input").value = "";
      }
      if (text) await write(deal, "message", { text });
    }
    await load(false);
    if (f.id === "message") focusFeed();
  } catch (err) {
    fail(err);
  } finally {
    submit.disabled = false;
  }
});
document.addEventListener("change", (e) => {
  if (e.target.dataset.filter) {
    filters[e.target.dataset.filter] = e.target.value;
    draw();
  }
});
document.addEventListener("input", (e) => {
  if (e.target.id === "search" && !deal) {
    q = e.target.value;
    draw();
    $("#search").focus();
    $("#search").setSelectionRange(q.length, q.length);
  }
});
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    $("#search")?.focus();
  }
  if (e.key === "Enter" && e.target.id === "search" && deal) {
    crmStorage.setItem("crmSearch", e.target.value);
    location.hash = deal.stage.startsWith("SALES_") ? "sales" : "execution";
  }
  if (e.key === "Enter" && e.target.matches("[role=button]")) e.target.click();
  if (e.target.matches("#detail-sheet [role=tab]") && ["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
    e.preventDefault();
    const index = detailTabs.findIndex(([id]) => id === panelTab);
    const next = e.key === "Home" ? 0 : e.key === "End" ? detailTabs.length - 1 :
      (index + detailTabs.length + (e.key === "ArrowRight" ? 1 : -1)) % detailTabs.length;
    openPanel(detailTabs[next][0]);
  }
});
document.addEventListener("dragstart", (e) => {
  const c = e.target.closest("[data-id]");
  if (c) e.dataTransfer.setData("text/plain", c.dataset.id);
});
document.addEventListener("dragover", (e) => {
  const task = e.target.closest(".task-line");
  if (e.target.closest("[data-column],.drop") ||
      e.dataTransfer.types.includes("Files") && task?.querySelector("[data-kind]")) e.preventDefault();
});
document.addEventListener("drop", async (e) => {
  const col = e.target.closest("[data-column]"),
    file = e.target.closest(".drop");
  const task = e.target.closest(".task-line");
  if (!file && task && e.dataTransfer.files.length) {
    const inputs = task.querySelectorAll("[data-kind]");
    if (!inputs.length) return;
    e.preventDefault();
    task.querySelector(".task-editor").open = true;
    if (inputs.length === 1 && e.dataTransfer.files.length === 1) inputs[0].files = e.dataTransfer.files;
    else toast("Выберите нужное поле для каждого документа.");
    return;
  }
  if (!file && !col) return;
  e.preventDefault();
  if (file) {
    file.querySelector("input").files = e.dataTransfer.files;
    return;
  }
  const d = db.items.find((x) => x.id === e.dataTransfer.getData("text/plain"));
  if (!d) return;
  try {
    await write(d, "advance", { target: col.dataset.column });
    await load(false);
  } catch (err) {
    fail(err);
  }
});
window.addEventListener("hashchange", () => {
  dialog.close();
  load();
});
load();
