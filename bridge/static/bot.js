/* Ответы ассистента виджетами (bridge/bot.py) и поручения коллегам.
   Использует из chat.html: S, esc, ic, inline, hm. Кнопки работают общими обработчиками: data-q (спросить),
   data-task (к задаче), data-pid (в проект), data-go (на экран). */
const btTone = t => t ? ` ${esc(t)}` : "";
const btPill = (label, tone) => label ? `<span class="bt-pill${btTone(tone)}">${esc(label)}</span>` : "";
const btDot = color => color ? `<i class="bt-dot" style="background:${esc(color)}"></i>` : "";
const btBtn = (label, attr, cls = "pri") => `<div class="btns"><button type="button" class="btn ${cls}" ${attr}>${esc(label)}</button></div>`;
const btFile = f => `<a class="bt-file" href="/files/${esc(f.id)}" target="_blank" rel="noopener">${ic("doc", 18, 1.8)}<b>${esc(f.name)}</b><span>${esc(f.meta || "")}</span></a>`;

function btPhases(b) {
  return `<div class="bt-ph">${b.phases.map((p, i) => `<span class="${i < b.phase ? "done" : i === b.phase ? "now" : ""}"><i></i>${esc(p)}</span>`).join("")}</div>`;
}
const btOrderRow = r => `<button type="button" class="bt-ord" data-pid="${esc(r.deal_id)}"><span class="bt-ord-h">${r.no ? `<span class="bt-no">${esc(r.no)}</span>` : ""}${btPill(r.pill, r.tone)}</span><b>${esc(r.name)}</b><span>${esc(r.text)}</span><small>${esc(r.meta)}</small></button>`;

const BT = {
  text: b => `<p>${inline(b.text)}</p>`,
  hint: b => b.text ? `<p class="bt-hint">${inline(b.text)}</p>` : "",
  cap_line: b => `<p class="bt-capline">${esc(b.text)}</p>`,
  chips: b => `<div class="bt-chips">${b.items.map(c => `<button type="button" class="chip" data-q="${esc(c.ask)}">${esc(c.label)}</button>`).join("")}</div>`,
  button: b => {
    const attr = b.task_id ? `data-task="${esc(b.task_id)}"` : b.deal_id ? `data-pid="${esc(b.deal_id)}"` : `data-go="${esc(b.go || "today")}"`;
    return b.link ? `<button type="button" class="more" ${attr}>${esc(b.label)} →</button>` : btBtn(b.label, attr);
  },
  title: b => `<div class="bt-title">${b.no ? `<span class="bt-no">${esc(b.no)}</span>` : ""}<button type="button" data-pid="${esc(b.deal_id)}">${esc(b.name)}</button></div>`,
  project: b => {
    const head = b.boxed
      ? `<div class="bt-head"><button type="button" class="bt-name" data-pid="${esc(b.deal_id)}">${btDot(b.color)}<span>${esc(b.name)}</span>${b.no ? `<span class="bt-no">${esc(b.no)}</span>` : ""}</button>${btPill(b.pill, b.tone)}</div>`
      : BT.title(b);
    let h = head + btPhases(b) + `<p>${esc(b.text)}</p>`;
    if (b.turn) h += `<p class="bt-hint">${esc(b.turn)}</p>`;
    if (b.facts && b.facts.length) h += `<div class="bt-facts">${b.facts.map(([k, v]) => `<div><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("")}</div>`;
    if (b.asked) h += `<p class="bt-sent">${ic("check", 14, 2.2)}${esc(b.asked)}</p>`;
    if (b.task_id) h += btBtn("Перейти к задаче", `data-task="${esc(b.task_id)}"`);
    return b.boxed ? `<div class="bt-box">${h}</div>` : h;
  },
  order: b => {
    const bar = b.steps ? `<div class="bt-steps">${Array.from({length: b.steps}, (_, i) => `<i class="${i + 1 < b.step ? "done" : i + 1 === b.step ? "now" : ""}"></i>`).join("")}</div>` : "";
    return `<div class="bt-ord-h">${b.no ? `<span class="bt-no">${esc(b.no)}</span>` : ""}${btPill(b.pill, b.tone)}</div>${BT.title({...b, no: ""})}${bar}${b.step ? `<p class="bt-hint">Этап ${b.step} из ${b.steps} · <span class="bt-blue">${esc(b.label)}</span></p>` : ""}<p>${esc(b.text)}</p><div class="bt-facts">${b.facts.map(([k, v]) => `<div><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("")}</div>`;
  },
  roles: b => `<div class="bt-list">${b.rows.map(([who, role]) => `<div class="bt-role"><span>${esc(who)}</span><b>${esc(role)}</b></div>`).join("")}</div>`,
  turns: b => `<div class="bt-list">${b.rows.map(r => `<button type="button" class="bt-turn" data-pid="${esc(r.deal_id)}"><span>${btDot(r.color)}${esc(r.name)}</span><b>${esc(r.text)}</b></button>`).join("")}</div>`,
  todo: b => `<div class="bt-list">${b.rows.map((r, i) => `<button type="button" class="bt-todo${r.hot ? " hot" : ""}" ${r.task_id ? `data-task="${esc(r.task_id)}"` : 'data-go="today"'}><i>${i + 1}</i><span><b>${esc(r.title)}</b><small>${esc(r.sub)}</small></span></button>`).join("")}</div>`,
  dated: b => `<div class="bt-list">${b.rows.map(r => `<button type="button" class="bt-dated" ${r.task_id ? `data-task="${esc(r.task_id)}"` : 'data-go="today"'}><span>${esc(r.date)}</span><span><b>${esc(r.title)}</b><small>${esc(r.sub)}</small></span></button>`).join("")}</div>`,
  files: b => `<div class="bt-files">${b.rows.map(btFile).join("")}</div>`,
  found: b => `<div class="bt-files">${btFile(b.file)}</div>${b.image ? `<img class="bt-prev" src="/files/${esc(b.file.id)}" alt="${esc(b.file.name)}" loading="lazy">` : b.file.kind ? `<div class="bt-box"><b>${esc(b.file.kind)}</b><span class="bt-hint">${esc(b.file.meta)}</span></div>` : ""}<div class="btns"><a class="btn pri" href="/files/${esc(b.file.id)}" target="_blank" rel="noopener">Открыть документ</a></div>`,
  tiles: b => `<div class="bt-tiles">${b.items.map(i => `<div class="bt-tile${btTone(i.tone)}"><b>${esc(i.v)}</b><span>${esc(i.l)}</span></div>`).join("")}</div>`,
  bars: b => `<div class="bt-bars">${b.rows.map(r => `<div class="bt-bar"><span><b>${esc(r.label)}</b>${r.sub ? `<small>${esc(r.sub)}</small>` : ""}</span><span class="bt-track"><i style="width:${Math.max(4, Math.round(r.w * 100))}%"></i></span><em>${esc(r.v)}</em></div>`).join("")}</div>`,
  orders: b => `<div class="bt-list">${b.rows.map(btOrderRow).join("")}</div>${b.more ? `<p class="bt-hint">И ещё ${b.more}.</p>` : ""}`,
  summary: b => `<div class="bt-list">${b.rows.map(r => `<div class="bt-sum"><i>!</i><span><b>${esc(r.title)}</b><span>${esc(r.text)}</span><button type="button" class="btn sm" ${r.task_id ? `data-task="${esc(r.task_id)}"` : 'data-go="today"'}>Перейти</button></span></div>`).join("")}</div>`,
  projects: b => `<div class="bt-projects">${b.rows.map(r => `<button type="button" data-pid="${esc(r.deal_id)}"><b>${esc(r.name)}</b><span>${esc(r.stage)}</span></button>`).join("")}</div>`,
  news: b => `<div class="bt-list">${b.rows.map(r => `<button type="button" class="bt-news" data-pid="${esc(r.deal_id)}"><span class="bt-news-h"><span>${btDot(r.color)}${esc(r.name)}</span><small>${esc(r.at)}</small></span><span>${esc(r.text)}</span></button>`).join("")}</div>`,
  journal: b => `<div class="bt-list">${b.rows.map(r => `<button type="button" class="bt-news" data-pid="${esc(r.deal_id)}"><small>${esc(r.at)}</small><b>${esc(r.title)}</b><small>${esc(r.sub)}</small></button>`).join("")}</div>`,
  cap: b => b.groups.map(g => `<p class="bt-capline">${esc(g.title)}</p><div class="cap-l">${g.items.map(i => `<button type="button" class="cap-i" data-q="${esc(i.ask)}"><span class="cap-t">${esc(i.title)}</span><span class="cap-q">«${esc(i.ask)}»</span></button>`).join("")}</div>`).join(""),
  sent: b => `<p class="bt-sent">${ic("check", 14, 2.2)}${esc(b.text)}</p>`,
  mention: b => `<div class="bt-box"><p><button type="button" class="bt-blue" data-pid="${esc(b.deal_id)}">@${esc(b.to)}</button> <span class="bt-hint">· ${esc(b.deal)}</span></p><p>${esc(b.text)}</p></div>`,
  taskcard: b => `<div class="bt-box"><div class="bt-ord-h"><span class="bt-pill ok">Задача</span>${b.deal ? `<span class="bt-hint">${esc(b.deal)}</span>` : ""}</div><b class="bt-big">${esc(b.title)}</b><p class="bt-hint">Кому: <b>${esc(b.to)}</b> · в работе${b.due ? " · до " + esc(b.due) : ""}</p></div>`,
  taskdraft: b => {
    const k = x => `td:${b.id}:${x}`, done = S.draft[k("done")], err = S.err["td" + b.id], busy = S.sending["td" + b.id];
    const text = S.draft[k("text")] ?? b.text, due = S.draft[k("due")] ?? b.due, roles = S.draft[k("roles")] ?? b.roles;
    const names = b.people.filter(p => roles.includes(p.role)).map(p => p.name.replace(/^Себе · /, "себе: "));
    if (done) return `<div class="bt-box"><div class="bt-ord-h"><span class="bt-pill ok">Задача</span>${b.deal ? `<span class="bt-hint">${esc(b.deal)}</span>` : ""}</div><b class="bt-big">${esc(text)}</b><p class="bt-hint">Кому: <b>${esc(names.join(", "))}</b>${due ? " · до " + esc(due.split("-").reverse().join(".")) : ""}${S.tdfile[b.id] ? " · 📎 " + esc(S.tdfile[b.id].name) : ""}</p></div><p class="bt-sent">${ic("check", 14, 2.2)}Задача сохранена</p>`;
    const chips = b.people.map(p => `<button type="button" class="chip${roles.includes(p.role) ? " on" : ""}" data-tdpick="${esc(b.id)}" data-role="${esc(p.role)}">${esc(p.name)}</button>`).join("");
    return `<div class="bt-box"><div class="bt-ord-h"><span class="bt-pill ok">Новая задача</span>${b.deal ? `<span class="bt-hint">${esc(b.deal)}</span>` : ""}</div>
      <label class="bt-field">Что нужно сделать<textarea data-k="${k("text")}" rows="3" placeholder="Например: проверить счёт завода">${esc(text)}</textarea></label>
      <p class="bt-hint">Кому — можно выбрать нескольких:</p><div class="bt-chips">${chips}</div>
      <label class="bt-field">Срок<input type="date" data-k="${k("due")}" value="${esc(due)}"></label>
      <label class="bt-field">Вложение<input type="file" data-tdfile="${esc(b.id)}">${S.tdfile[b.id] ? `<span class="bt-hint">📎 ${esc(S.tdfile[b.id].name)}</span>` : ""}</label>
      <div class="btns"><button type="button" class="btn pri" data-tdsave="${esc(b.id)}"${busy ? " disabled" : ""}>Сохранить задачу</button></div>${err ? `<span class="hint bad">${esc(err)}</span>` : ""}</div>`;
  },
  letter: b => {
    const done = b.sent || S.draft["lt:" + b.id + ":sent"], err = S.err["lt" + b.id], busy = S.sending["lt" + b.id];
    const body = S.draft["lt:" + b.id + ":body"] ?? b.body, email = S.draft["lt:" + b.id + ":email"] ?? b.email;
    let h = `<div class="bt-box"><p class="bt-hint">Кому: <b>${esc(b.to)}</b> · ${esc(b.deal)}</p>`;
    if (done) h += `<p class="bt-hint">${esc(email)}</p><p class="bt-letter">${esc(body)}</p></div><p class="bt-sent">${ic("check", 14, 2.2)}Письмо отправлено</p>`;
    else h += `<label class="bt-field">Почта получателя<input type="email" data-k="lt:${b.id}:email" value="${esc(email)}" placeholder="zakaz@zavod.kz" autocomplete="off"></label><label class="bt-field">Текст<textarea data-k="lt:${b.id}:body" rows="6">${esc(body)}</textarea></label><p class="bt-blue">${ic("spark", 13, 2.2)} Текст подготовил Entryx AI — проверьте и отправьте</p></div>${err ? `<span class="hint bad">${esc(err)}</span>` : ""}<div class="btns"><button type="button" class="btn pri" data-letter="${b.id}"${busy ? " disabled" : ""}>${busy ? "Отправляю…" : "Отправить"}</button></div>`;
    return h;
  },
};

const botHTML = widget => `<div class="bt">${(widget.blocks || []).map(b => { if (b.t === "taskdraft") S.tdcards[b.id] = b; return BT[b.t] ? BT[b.t](b) : ""; }).join("")}</div>`;
// Одна строка для списка уведомлений: первый текст ответа.
const botPreview = widget => { const b = (widget.blocks || []).find(x => x.text || x.name || x.title); return b ? (b.text || b.name || b.title).replace(/\*\*/g, "") : "Ответ"; };

/* ---------- поручения: что пришло мне и ответы на мои ---------- */
const ERRAND_TITLE = {ask: "Вопрос", where: "Вопрос", task: "Задача", tell: "Сообщение", mention: "Вас тегнули"};
const myErrands = () => (S.me && S.me.errands) || [];
const openErrands = () => myErrands().filter(e => !e.mine && e.open && e.kind !== "mention");

function errandHTML(e) {
  const meta = [e.deal, e.due ? "до " + e.due : ""].filter(Boolean).join(" · ");
  if (e.mine) return `<div class="m" id="er-${e.id}"><div class="bt-box"><p class="bt-hint">${esc(e.from)} ${e.kind === "task" ? "по задаче" : "отвечает на"} «${esc(e.text)}»${meta ? " · " + esc(meta) : ""}</p><p>${esc(e.reply)}</p></div></div>`;
  let h = `<div class="bt-ord-h"><span class="bt-pill ${e.kind === "task" ? "ok" : "info"}">${esc(ERRAND_TITLE[e.kind] || "Сообщение")} · ${esc(e.from)}</span>${meta ? `<span class="bt-hint">${esc(meta)}</span>` : ""}</div><p class="bt-big">${esc(e.text)}</p>`;
  const err = S.err["er" + e.id], off = S.sending["er" + e.id] ? " disabled" : "";
  const input = ph => `<label class="bt-field"><span class="sr">Ответ</span><input data-k="er:${e.id}" value="${esc(S.draft["er:" + e.id] || "")}" placeholder="${ph}" autocomplete="off"></label>`;
  if (e.file) h += `<p class="bt-hint">📎 <a href="/api/bot/file/${e.id}?agent=${encodeURIComponent(S.agent)}" target="_blank" rel="noopener">${esc(e.file)}</a></p>`;
  if (e.open && (e.kind === "ask" || e.kind === "where")) h += input("Напишите ответ") + `<div class="btns"><button type="button" class="btn pri" data-reply="${e.id}"${off}>Ответить</button></div>`;
  else if (e.open && e.kind === "task") h += input("Комментарий, если нужен") + `<div class="btns"><button type="button" class="btn pri" data-reply="${e.id}"${off}>Готово</button></div>`;
  else if (e.open && e.kind === "mention") h += `<div class="btns"><button type="button" class="btn sm" data-reply="${e.id}"${off}>Понятно</button></div>`;
  else if (e.reply) h += `<p class="bt-sent">${ic("check", 14, 2.2)}Вы ответили: ${esc(e.reply)}</p>`;
  if (err) h += `<span class="hint bad">${esc(err)}</span>`;
  return `<div class="m" id="er-${e.id}"><div class="bt-box">${h}</div></div>`;
}

async function btPost(key, url, body, after) {
  if (S.sending[key]) return;
  S.sending[key] = true; delete S.err[key]; renderPhone();
  try {
    const r = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({agent: S.agent, ...body})});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || "мост ответил " + r.status);
    after();
  } catch (e) { S.err[key] = e.message; }
  delete S.sending[key];
  await loadMe(); renderPhone();
}
const sendErrandReply = id => btPost("er" + id, "/api/bot/reply", {id, text: S.draft["er:" + id] || ""}, () => { delete S.draft["er:" + id]; });
function toggleTaskPerson(id, role) {
  const card = S.tdcards[id] || {}, key = `td:${id}:roles`, now = S.draft[key] ?? card.roles ?? [];
  S.draft[key] = now.includes(role) ? now.filter(r => r !== role) : [...now, role];
  delete S.err["td" + id]; renderPhone();
}
async function saveTask(id) {
  const card = S.tdcards[id] || {}, k = x => `td:${id}:${x}`;
  const file = S.tdfile[id] ? await readB64(S.tdfile[id]) : null;
  btPost("td" + id, "/api/bot/task", {text: S.draft[k("text")] ?? card.text ?? "", due: S.draft[k("due")] ?? card.due ?? "",
    roles: S.draft[k("roles")] ?? card.roles ?? [], deal_id: card.deal_id || "", file}, () => { S.draft[k("done")] = true; });
}
function sendLetter(id) {
  const field = k => { const el = document.querySelector(`[data-k="lt:${id}:${k}"]`); return el ? el.value : ""; };
  const email = field("email"), body = field("body");
  S.draft[`lt:${id}:email`] = email; S.draft[`lt:${id}:body`] = body;
  btPost("lt" + id, "/api/bot/letter", {id, email, body}, () => { S.draft[`lt:${id}:sent`] = true; });
}
