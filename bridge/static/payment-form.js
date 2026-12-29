/* Экран «Оплата счёта»: подать заявку, согласовать, увидеть решение. Не зависит от остального кода: PayRequest.mount(api).
   api: { me:{login,name}, info:{dir,title,payers,object,steps:[{key,login,name}]}, watch(cb), create, resend, withdraw, decide(id,{a,note,stage,ver}), green? }
   Заявка проходит шаги info.steps по порядку, затем попадает финдиру (stage: 'fin'). */
(function (G) {
'use strict';
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const money = n => new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 }).format(n) + ' ₸';
const day = v => v ? new Date(String(v).length === 10 ? v + 'T12:00:00' : v).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' }) : '';
const iso = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
const CSS = `.pr{position:fixed;inset:0;z-index:900;overflow:auto;background:#fff;color:#16171d;font:16px/1.45 Inter,system-ui,sans-serif}.pr *{box-sizing:border-box}.pr-in{max-width:768px;margin:0 auto;padding:18px 16px 110px}
.pr h1{font-size:28px;line-height:1.15;margin:0;letter-spacing:-.02em;text-wrap:balance}.pr h2{font-size:20px;margin:6px 0 0}.pr p{margin:0}.pr .mut{color:#666975;font-size:14px}.pr-h{display:flex;gap:12px;align-items:center;margin-bottom:18px}
.pr button,.pr input,.pr textarea{font:inherit;color:inherit}.pr-b{border:0;background:none;width:44px;height:44px;border-radius:12px;cursor:pointer;font-size:24px}.pr-p{display:block;width:100%;border:0;border-radius:14px;background:#16171d;color:#fff!important;font-weight:600;min-height:54px;padding:12px;cursor:pointer}.pr-p:disabled{opacity:.5}.pr-s{border:1px solid #d9dae0;background:#fff;border-radius:12px;min-height:46px;padding:10px 16px;cursor:pointer}
.pr-c{display:block;width:100%;text-align:left;border:1px solid #e4e5ea;border-radius:18px;background:#fff;padding:16px;margin-top:12px;cursor:pointer}.pr-c>div:first-child{display:flex;justify-content:space-between;gap:12px;font-size:13px;color:#666975}
.pr-g{display:grid;grid-template-columns:repeat(3,1fr);gap:4px;margin:12px 0 10px}.pr-g i{height:4px;border-radius:2px;background:#e4e5ea}.pr-g .d{background:#3f9d5d}.pr-g .n{background:#7a42d1}.pr-g .x{background:#b3261e}
.pr-t{font-size:15px;color:#6a35bd}.pr-t.ok{color:#2b7a45}.pr-t.bad{color:#a32019}.pr-t.me{color:#a14a00}
.pr label{display:block;margin-top:14px;font-size:14px;font-weight:600}.pr label input,.pr label textarea{display:block;width:100%;margin-top:6px;border:1px solid #cfd0d8;border-radius:12px;padding:12px 14px;font-size:16px;font-weight:400;background:#fff;min-height:48px}.pr label select{display:block;width:100%;margin-top:6px;border:1px solid #cfd0d8;border-radius:12px;padding:12px 14px;font:400 16px/1.3 inherit;min-height:48px;background:#fff}.pr.g{background:#f1f4ee}.pr.g .pr-p{background:#1f4e3b}.pr.g .pr-g .n{background:#9bbf2f}.pr.g .pr-t:not(.ok):not(.bad):not(.me){color:#2c6a4f}.pr-up{position:relative;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;min-height:104px;border:2px dashed #a9b8ae;border-radius:16px;background:#fff;text-align:center;padding:14px}.pr-up:hover,.pr-up:focus-within{border-color:#1f4e3b}.pr-up:focus-within{outline:3px solid #a98be0;outline-offset:2px}.pr-up input{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer}.pr-up b{font-size:18px}.pr-up span{color:#5d6962;font-size:14px}.pr-rd:empty{display:none}.pr-rd{margin-top:12px!important;padding:12px 14px;border-radius:12px;background:#e9eef0;font-size:15px}.pr-rd.ok{background:#e2f1e3;color:#1d5a35}.pr-rd.bad{background:#fdf0e4;color:#7d3c05}.pr label .ai{border-color:#4f9a68;background:#f5fbf4}.pr-u{border:0;padding:0;margin:14px 0 0;display:flex;gap:8px}.pr-u legend{font-size:14px;font-weight:600;padding:0;margin-bottom:6px}.pr .pr-u label{margin:0;flex:1;position:relative;font-size:16px}.pr .pr-u input{position:absolute;inset:0;width:100%;height:100%;margin:0;opacity:0;cursor:pointer}.pr-u span{display:flex;align-items:center;justify-content:center;min-height:48px;border:1px solid #cfd0d8;border-radius:12px;background:#fff}.pr-u input:checked+span{background:#16171d;border-color:#16171d;color:#fff}.pr.g .pr-u input:checked+span{background:#1f4e3b;border-color:#1f4e3b}.pr .pr-u .urgent input:checked+span{background:#a83a10;border-color:#a83a10;color:#fff}.pr-u input:focus-visible+span{outline:3px solid #a98be0;outline-offset:2px}.pr-hot{color:#a83a10;margin-right:6px}.pr-tabs{display:flex;gap:8px;margin-top:20px}.pr-tabs button{border:0;background:#fff;border-radius:12px;min-height:44px;padding:8px 16px;cursor:pointer;font-weight:600;color:#4a5650}.pr-tabs [aria-selected=true]{background:#dcebc0;color:#173d2e}.pr-d{margin-top:16px}.pr-d summary{cursor:pointer;min-height:44px;display:flex;align-items:center;font-size:15px;color:#1f5c43;font-weight:600}.pr a{color:#1f5c43}.pr label textarea{min-height:92px;resize:vertical}.pr small{font-weight:400;color:#666975}
.pr :focus-visible{outline:3px solid #a98be0;outline-offset:2px}.pr-f{display:flex;justify-content:space-between;gap:10px;align-items:center;padding:8px 12px;background:#f3f3f6;border-radius:10px;margin-top:6px;font-size:14px}.pr-f span{overflow-wrap:anywhere}.pr-e{color:#a32019;margin-top:12px!important}.pr dl{display:grid;grid-template-columns:130px 1fr;gap:10px;margin:18px 0}.pr dt{color:#666975;font-size:14px}.pr dd{margin:0;overflow-wrap:anywhere}.pr-n{background:#fdf0e4;border-radius:14px;padding:14px;margin-top:14px}.pr-r{display:flex;flex-wrap:wrap;gap:10px;margin-top:18px}.pr-2{display:grid;grid-template-columns:1fr 1fr;gap:0 14px}@media(max-width:560px){.pr-2{grid-template-columns:1fr}.pr dl{grid-template-columns:1fr;gap:2px}.pr dd{margin-bottom:10px}}`;
let auto = {}, rd = '', job = 0, tab = 'now', api, root, stop, L = [], scr = 'list', cur = null, draft = {}, files = [], err = '', failed = '';
const steps = d => d.steps || [], at = d => d.stage || 'fin', lastNo = d => (d.log || []).slice().reverse().find(x => x.a !== 'ok');
const mineToDo = d => d.actions.includes('approve') && ['head', 'acc'].includes(at(d));
const end = d => d.cmd === 'withdrawn' || at(d) === 'no' || ['paid', 'closed', 'rejected', 'cancelled'].includes((d.out || {}).st);
const wait = d => d.ver > ((d.out || {}).ver || 0); // решение ещё не относится к этой редакции
function stage(d) { // [текст, цвет, этап: 1 у финдира, 2 оплата, 3 готово; до финдира 0 и меньше]
  const o = d.out || {}, me = d.author === api.me.login; if (d.cmd === 'withdrawn') return ['Отозвана', 'bad', -1];
  if (at(d) === 'back') return [`${(lastNo(d) || {}).name || 'Согласующий'}: вернуть на исправление`, 'me', -1]; if (at(d) === 'no') return [`${(lastNo(d) || {}).name || 'Согласующий'}: отклонено`, 'bad', -1];
  const i = steps(d).findIndex(s => s.key === at(d)); if (i >= 0) return [mineToDo(d) ? 'Ждёт вашего «ок»' : `Ждёт «ок»: ${steps(d)[i].name}`, mineToDo(d) ? 'me' : '', i + 1 - steps(d).length]; if (!d.out || wait(d) && o.st === 'returned') return ['У Мадины на решении', '', 1];
  return ({ fin: o.paid ? [`Оплачено ${money(o.paid)}, по остатку решает Мадина`, '', 1] : ['У Мадины на решении', '', 1], returned: [me ? 'Вернули: исправьте и отправьте снова' : 'Мадина вернула на исправление', 'me', -1], postponed: ['Отложена' + (o.until ? ' до ' + day(o.until) : '') + (o.note ? '. ' + o.note : ''), '', 1], topay: [`Утверждено ${money(o.approved)}, ждите оплату${o.plan ? ' ' + day(o.plan) : ''}`, '', 2],
    partial: [`Оплачено ${money(o.paid)} из ${money(o.approved)}`, '', 2], paid: ['Оплачена. Принесите закрывающие документы', 'ok', 3], closed: ['Оплачена, документы приняты', 'ok', 3], rejected: ['Отклонена', 'bad', -1], cancelled: ['Отозвана', 'bad', -1] })[o.st] || ['В работе', '', 1];
}
const bar = (d, s) => { const k = steps(d).length, n = s[2] + k, bad = s[1] === 'bad' || s[2] === -1 && s[1] === 'me' && !mineToDo(d); return `<span class="pr-g" style="grid-template-columns:repeat(${3 + k},1fr)" aria-hidden="true">${Array.from({ length: 3 + k }, (_, i) => `<i class="${bad ? i === 0 ? 'd' : i === 1 ? 'x' : '' : i < n ? 'd' : i === n ? 'n' : ''}"></i>`).join('')}</span>`; };
const head = (t, s) => `<div class="pr-h">${scr === 'list' && !api.onClose ? '' : '<button class="pr-b" type="button" data-pr="back" aria-label="Назад">‹</button>'}<div><h1>${esc(t)}</h1>${s ? `<p class="mut">${esc(s)}</p>` : ''}</div></div>`;
/* короткий экран (завод): только «Мои заявки» и «История» */
const short = () => !!api.green && api.info.create !== false;
function mine2() {
  const now = L.filter(d => !end(d)), old = L.filter(end), X = tab === 'old' ? old : now, b = (k, t, n) => `<button type="button" role="tab" aria-selected="${tab === k}" data-tab="${k}">${t}${n ? ` · ${n}` : ''}</button>`;
  return head('Заявки на оплату', [api.me.name, api.info.title].filter(Boolean).join(' · ')) + '<button class="pr-p" type="button" data-pr="new">Новая заявка</button>' + (failed ? `<p class="pr-e">${esc(failed)}</p>` : '') + `<div class="pr-tabs" role="tablist">${b('now', 'Мои заявки', now.length)}${b('old', 'История', old.length)}</div>` +
    (X.length ? cards(X) : `<p class="mut" style="margin-top:24px;text-align:center">${tab === 'old' ? 'Здесь будут оплаченные, отклонённые и отозванные заявки.' : 'Заявок в работе нет.'}</p>`);
}
function list() {
  if (short()) return mine2();
  const todo = L.filter(mineToDo).sort((a, b) => (b.urgency === 'urgent') - (a.urgency === 'urgent')), rest = L.filter(d => !mineToDo(d)), t = todo.length ? `<h2 style="margin-top:22px">Ждут вашего «ок» · ${todo.length}</h2>${cards(todo)}` : api.info.create === false ? '<p class="mut" style="margin-top:24px;text-align:center">Сейчас согласовывать нечего. Новые заявки появятся здесь.</p>' : '';
  return head('Заявки на оплату', [api.me.name, api.info.title].filter(Boolean).join(' · ')) + (api.info.create === false ? '' : '<button class="pr-p" type="button" data-pr="new">Новая заявка на оплату</button>') + (failed ? `<p class="pr-e">${esc(failed)}</p>` : '') + t + (rest.length ? (todo.length || api.info.create === false ? '<h2 style="margin-top:26px">Остальные</h2>' : '') + cards(rest) : L.length || api.info.create === false ? '' : '<p class="mut" style="margin-top:24px;text-align:center">Заявок пока нет. Создайте первую, здесь будет видно решение и оплату.</p>');
}
function cards(X) {
  return X.map(d => { const s = stage(d); return `<button type="button" class="pr-c" data-open="${esc(d.id)}"><div><span>${esc(d.object || 'Без объекта')}</span><time>${d.urgency === 'urgent' && !end(d) ? '<b class="pr-hot">Срочно</b> ' : ''}${day(d.created)}</time></div><h2>${money(d.amount)}</h2><p>${esc(d.supplier)}</p><p class="mut">${esc(d.purpose)}${d.author !== api.me.login ? ' · ' + esc(d.authorName) : ''}</p>${bar(d, s)}<p class="pr-t ${s[1]}">${esc(s[0])}</p></button>`; }).join('');
}
function form() {
  const d = draft, i = (n, t, a, h) => `<label>${t}${h ? ` <small>${h}</small>` : ''}<input name="${n}" value="${esc(d[n] || '')}" ${a || ''}></label>`;
  const extra = `${i('object', 'ЖК / объект', 'list="pr-ob" maxlength="200" placeholder="Например, ЖК Отау"', 'если есть')}<datalist id="pr-ob">${(api.objects ? api.objects() : []).map(x => `<option value="${esc(x)}"></option>`).join('')}</datalist>
   <div class="pr-2">${i('invoice', '№ счёта', 'maxlength="80"', 'если есть')}${i('bin', 'БИН / ИИН', 'inputmode="numeric" maxlength="12"', 'если знаете')}</div>${(api.info.payers || []).length > 1 ? `<label>Кто платит<select name="payer">${api.info.payers.map(p => `<option value="${esc(p[0])}" ${p[0] === d.payer ? 'selected' : ''}>${esc(p[1])}</option>`).join('')}</select></label>` : ''}`, more = !!(d.invoice || d.bin || d.payer && d.payer !== api.info.defaultPayer);
  return head(cur ? 'Исправить заявку' : 'Заявка на оплату', 'Поставщику или подрядчику') + `<form novalidate><div class="pr-up"><input type="file" multiple accept="image/jpeg,image/png,image/webp,.pdf,.heic,.heif" aria-label="Фото или PDF счёта"><b>Фото или PDF счёта</b><span>${api.read ? 'Поля ниже заполнятся сами' : 'До 5 файлов по 10 МБ'}</span></div><div id="pr-fl">${fl()}</div><p id="pr-rd" class="pr-rd" role="status">${rd}</p>${i('amount', 'Сумма, ₸', 'inputmode="decimal" placeholder="1 250 000"')}${i('supplier', 'Кому платим', 'maxlength="200" placeholder="ТОО «Поставщик»"')}
   <label>За что<textarea name="purpose" maxlength="2000" placeholder="Например: доводчики, 40 шт., предоплата 50%">${esc(d.purpose || '')}</textarea></label>
   <label>Зачем и почему<textarea name="reason" maxlength="1000" placeholder="Для какой работы нужно, почему сейчас и что будет, если не оплатить">${esc(d.reason || '')}</textarea></label>
   <fieldset class="pr-u"><legend>Срочность</legend>${[['normal', 'Не срочно'], ['urgent', 'Срочно']].map(u => `<label class="${u[0]}"><input type="radio" name="urgency" value="${u[0]}" ${(d.urgency || 'normal') === u[0] ? 'checked' : ''}><span>${u[1]}</span></label>`).join('')}</fieldset>${short() ? '' : extra}${i('due', 'Оплатить до', `type="date" min="${iso()}"`)}
   ${short() ? `<details class="pr-d"${more ? ' open' : ''}><summary>Ещё: объект, плательщик, № счёта, БИН</summary>${extra}</details>` : ''}
   <p class="mut" id="pr-route" style="margin-top:16px">${esc(route())} Решение и оплату увидите здесь.</p><p class="pr-e" role="alert">${esc(err)}</p><button class="pr-p" style="margin-top:14px">${cur ? 'Отправить снова' : 'Отправить'}</button></form>`;
}
const route = () => { const s = draft.payer && draft.payer !== 'entryx' ? api.info.steps.map(x => x.name) : []; return s.length ? `Согласование по порядку: ${s.concat('Мадина').join(' → ')}.` : 'Заявка сразу придёт Мадине.'; };
const fl = () => files.map((f, i) => `<div class="pr-f"><span>${esc(f.name)}</span><button type="button" class="pr-s" style="min-height:36px;padding:4px 12px" data-rm="${i}">Убрать</button></div>`).join('');
function detail() {
  const d = L.find(x => x.id === cur); if (!d) return head('Заявка') + '<p class="mut">Заявка не найдена.</p>'; const s = stage(d), o = d.out || {}, back = d.actions.includes('resend'), no = lastNo(d), todo = mineToDo(d);
  const row = (k, v) => v ? `<dt>${k}</dt><dd>${esc(v)}</dd>` : '';
  return head(money(d.amount), d.supplier) + bar(d, s) + `<p class="pr-t ${s[1]}">${esc(s[0])}</p>${['back', 'no'].includes(at(d)) && no ? `<div class="pr-n"><b>${esc(no.name)}</b><p>${esc(no.note)}</p></div>` : ''}${at(d) === 'fin' && o.note && !wait(d) && o.st !== 'postponed' ? `<div class="pr-n"><b>Комментарий Мадины</b><p>${esc(o.note)}</p></div>` : ''}
   <dl>${row('За что', d.purpose)}${row('Зачем и почему', d.reason)}${row('Срочность', d.urgency === 'urgent' ? 'Срочно' : d.urgency ? 'Не срочно' : '')}${row('Объект', d.object)}${row('№ счёта', d.invoice)}${row('БИН / ИИН', d.bin)}${row('Оплатить до', day(d.due))}${row('Кто платит', ((api.info.payerLabels || api.info.payers || []).find(p => p[0] === d.payer) || [])[1])}${(d.files || []).length ? `<dt>Файлы</dt><dd>${d.files.map(f => `<a href="${esc(api.file(d.id, f.id))}" target="_blank" rel="noopener">${esc(f.name)}</a>`).join('<br>')}</dd>` : ''}${row('Подал', d.authorName)}${row('Номер', o.no)}${row('Правки', d.fixed ? 'Мадина поправила данные заявки' : '')}${(d.log || []).filter(x => x.ver === d.ver && x.a === 'ok').map(x => row(x.name, 'Согласовано ' + day(x.at) + (x.note ? ': ' + x.note : ''))).join('')}</dl>${todo ? '<label>Комментарий <small>нужен, если возвращаете или отклоняете</small><textarea id="pr-nt" maxlength="500"></textarea></label>' : ''}<p class="pr-e" role="alert">${esc(err)}</p>
   <div class="pr-r">${todo ? '<button type="button" class="pr-p" data-dec="ok">Согласовать</button><button type="button" class="pr-s" data-dec="back">Вернуть</button><button type="button" class="pr-s" data-dec="no">Отклонить</button>' : ''}${back ? '<button type="button" class="pr-p" data-pr="fix">Исправить и отправить</button>' : ''}${d.actions.includes('withdraw') ? '<button type="button" class="pr-s" data-pr="wd">Отозвать заявку</button>' : ''}</div>`;
}
function draw() { if (!root) return; const y = root.scrollTop; root.innerHTML = `<div class="pr-in">${scr === 'new' ? form() : scr === 'one' ? detail() : list()}</div>`; if (scr === 'new') {
  const discard = document.createElement('button');
  discard.type = 'button'; discard.className = 'pr-b'; discard.dataset.pr = 'discard';
  discard.textContent = 'Удалить черновик'; root.querySelector('.pr-in').append(discard);
} root.scrollTop = y; }
const draftKey = id => 'payment:' + api.me.login + ':' + (id || 'new');
function saveDraft() {
  if (scr === 'new' && api.me?.login) EntryxFormDraft.save(draftKey(cur), {draft, files});
}
async function restoreDraft(id) {
  const start = job;
  if (!api.me?.login) return;
  const saved = await EntryxFormDraft.read(draftKey(id));
  if (!saved || !root || scr !== 'new' || cur !== id || job !== start) return;
  draft = saved.draft; files = saved.files; draw();
}
const go = s => { scr = s; err = ''; draw(); root.scrollTop = 0; api.onNavigate?.(s, cur); };
async function click(e) {
  const b = e.target.closest('button'); if (!b) return; if (b.dataset.rm) { files.splice(+b.dataset.rm, 1); saveDraft(); root.querySelector('#pr-fl').innerHTML = fl(); return; }
  if (b.dataset.tab) { tab = b.dataset.tab; return draw(); }
  if (b.dataset.dec) { const d = L.find(x => x.id === cur), note = root.querySelector('#pr-nt').value.trim(), e2 = root.querySelector('.pr-e'); if (b.dataset.dec !== 'ok' && note.length < 3) { e2.textContent = 'Напишите причину: её увидит автор заявки'; root.querySelector('#pr-nt').focus(); return; }
    root.querySelectorAll('[data-dec]').forEach(x => { x.disabled = true; }); try { await api.decide(cur, { a: b.dataset.dec, note, stage: at(d), ver: d.ver }); cur = null; go('list'); } catch (x) { root.querySelectorAll('[data-dec]').forEach(y => { y.disabled = false; }); e2.textContent = 'Не удалось сохранить. ' + x.message; } return; }
  if (b.dataset.open) { cur = b.dataset.open; return go('one'); } const a = b.dataset.pr; if (!a) return;
  if (a === 'discard') {
    if (!confirm('Удалить черновик заявки?')) return;
    if (api.me?.login) await EntryxFormDraft.clear(draftKey(cur));
    draft = {object:api.info.object || '', payer:api.info.defaultPayer};
    files = []; job++; auto = {}; rd = ''; draw(); return;
  }
  if (a === 'new') { cur = null; draft = { object: api.info.object || '', payer: api.info.defaultPayer }; auto = {}; rd = ''; job++; files = []; go('new'); return restoreDraft(cur); }
  if (a === 'back') return scr === 'list' || api.startNew && scr === 'new' && !cur ? close() : scr === 'new' && cur ? go('one') : (cur = null, go('list'));
  if (a === 'fix') { const d = L.find(x => x.id === cur); draft = Object.assign({}, d, { amount: String(d.amount) }); files = (d.files || []).slice(); if (draft.due < iso()) draft.due = ''; auto = {}; rd = ''; job++; go('new'); return restoreDraft(cur); }
  if (a === 'wd') { b.disabled = true; try { await api.withdraw(cur); } catch (x) { b.disabled = false; root.querySelector('.pr-e').textContent = 'Не удалось отозвать. ' + x.message; } }
}
async function submit(e) {
  e.preventDefault(); const f = e.target, g = n => f.elements[n].value.trim(), d = { supplier: g('supplier'), purpose: g('purpose'), reason: g('reason'), urgency: g('urgency') === 'urgent' ? 'urgent' : 'normal', object: g('object'), invoice: g('invoice'), bin: g('bin'), due: g('due'), payer: f.elements.payer ? g('payer') : ((api.info.payers || [])[0] || [''])[0] }, amount = Number(g('amount').replace(/[\s\u00a0₸]/g, '').replace(',', '.'));
  const bad = m => { if (/БИН/.test(m)) { const x = root.querySelector('.pr-d'); if (x) x.open = true; } root.querySelector('.pr-e').textContent = m; root.querySelector('.pr-e').scrollIntoView({ block: 'center' }); };
  if (!(amount > 0) || amount > 1e11) return bad('Укажите сумму числом'); if (d.supplier.length < 2) return bad('Укажите, кому платим'); if (d.purpose.length < 3) return bad('Напишите, за что платим'); if (d.reason.length < 10) return bad('Напишите, зачем нужен платёж и почему сейчас'); if (!d.due) return bad('Укажите, до какого числа оплатить'); if (d.due < iso()) return bad('Эта дата уже прошла'); if (d.bin && !/^\d{12}$/.test(d.bin)) return bad('В БИН / ИИН должно быть 12 цифр');
  d.amount = Math.round(amount * 100) / 100; const b = f.querySelector('.pr-p'); b.disabled = true; b.textContent = 'Отправляю…';
  try { const id = cur ? (await api.resend(cur, d, files), cur) : await api.create(d, files); if (api.me?.login) await EntryxFormDraft.clear(draftKey(cur)); draft = {}; files = []; cur = id; go('one'); }
  catch (x) { b.disabled = false; b.textContent = cur ? 'Отправить снова' : 'Отправить'; bad('Не удалось отправить. ' + x.message); }
}
function input(e) {
  const n = e.target.name;
  if (scr !== 'new' || !n) return;
  draft[n] = e.target.value;
  saveDraft();
  delete auto[n];
  e.target.classList.remove('ai');
  if (n === 'payer') root.querySelector('#pr-route').textContent = route() + ' Решение и оплату увидите здесь.';
}
/* счёт → поля. То, что человек вписал сам, не трогаем */
const say = (t, k) => { rd = t; const p = root && root.querySelector('#pr-rd'); if (p) { p.textContent = t; p.className = 'pr-rd ' + (k || ''); } };
const workday = n => { const d = new Date(); while (n > 0) { d.setDate(d.getDate() + 1); if (d.getDay() % 6) n--; } return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
const bare = t => String(t || '').toLowerCase().replace(/тоо|ип|[^a-zа-яё0-9]/g, '');
async function scan(list) {
  const my = ++job, f = list.find(x => /pdf|^image\//i.test(x.type) || /\.(pdf|jpe?g|png|webp|heic)$/i.test(x.name)); if (!f || !api.read) return;
  say('Читаю счёт…', 'on'); let o; try { o = await api.read(f); } catch (e) { if (my === job && root) say(e.message + '. Заполните поля сами.', 'bad'); return; }
  if (my !== job || !root || scr !== 'new') return; const F = root.querySelector('form'), put = [];
  const set = (n, v, t) => { const e = F.elements[n]; if (!e || !v || e.value.trim() && !auto[n] && !(n === 'object' && e.value === api.info.object)) return; e.value = v; draft[n] = v; auto[n] = 1; e.classList.add('ai'); if (t) put.push(t); };
  const kzt = o.currency === 'KZT'; if (kzt && o.total) set('amount', new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 }).format(o.total), 'сумма');
  set('supplier', o.supplier, 'получатель'); set('purpose', o.what, 'за что'); set('invoice', o.invoice, '№ счёта'); set('bin', o.bin, 'БИН');
  if (o.total || o.supplier) set('due', o.due >= iso() ? o.due : workday(3), o.due >= iso() ? 'срок' : '');
  const b = bare(o.buyer), pay = b && (api.info.payers || []).find(p => b.includes(bare(p[1]))); if (pay && F.elements.payer && !draft.payer) { F.elements.payer.value = pay[0]; draft.payer = pay[0]; put.push('плательщик'); }
  saveDraft();
  if (!put.length) return say('Не нашёл в файле данных счёта. Заполните поля сами.', 'bad');
  const twin = L.find(d => d.id !== cur && d.cmd !== 'withdrawn' && o.invoice && String(d.invoice || '').trim() === o.invoice && (o.bin && d.bin === o.bin || bare(d.supplier) === bare(o.supplier)));
  const miss = [!F.elements.amount.value && 'сумму', !F.elements.supplier.value && 'получателя', !F.elements.purpose.value && 'за что платим'].filter(Boolean);
  say([twin ? `По счёту № ${o.invoice} уже есть заявка на ${money(twin.amount)}. Проверьте, не дубль ли это.` : '', !kzt && o.currency && o.total ? `Счёт в валюте: ${new Intl.NumberFormat('ru-RU').format(o.total)} ${o.currency}. Впишите сумму в тенге.` : '', miss.length && (!o.currency || kzt || miss.length > 1 || miss[0] !== 'сумму') ? `Не нашёл ${miss.join(', ')}.` : '', `Заполнено из счёта: ${put.join(', ')}. Сверьте со счётом.`, auto.due && !(o.due >= iso()) ? 'Срок поставил сам: 3 рабочих дня.' : ''].filter(Boolean).join(' '), twin || miss.length ? 'bad' : 'ok');
}
function change(e) { if (e.target.type !== 'file') return; const n = [...e.target.files]; e.target.value = ''; const p = root.querySelector('.pr-e'); if (files.length + n.length > 5 || n.some(x => x.size > 10485760)) { p.textContent = 'До 5 файлов, каждый не больше 10 МБ'; return; } p.textContent = ''; files.push(...n); saveDraft(); root.querySelector('#pr-fl').innerHTML = fl(); scan(n); }
function mount(a) {
  close(true); api = Object.assign({ info: {}, file: id => '/_blob/' + id }, a); api.info = api.info || {}; scr = a.openId ? 'one' : a.startNew ? 'new' : 'list'; tab = 'now'; cur = a.openId; L = a.items; draft = { payer: api.info.defaultPayer }; files = []; auto = {}; rd = ''; failed = ''; err = ''; if (!document.getElementById('pr-css')) { const s = document.createElement('style'); s.id = 'pr-css'; s.textContent = CSS; document.head.append(s); }
  root = document.createElement('div'); root.className = 'pr' + (api.green ? ' g' : ''); document.documentElement.append(root); root.addEventListener('click', click); root.addEventListener('submit', submit); root.addEventListener('input', input); root.addEventListener('change', change); draw();
  if (scr === 'new') restoreDraft(cur);
  stop = api.watch(x => { L = x.map(d => d.out && d.out.fix && d.out.ver === d.ver ? Object.assign({}, d, d.out.fix, { fixed: true }) : d).sort((p, q) => String(q.created).localeCompare(String(p.created))); failed = ''; if (scr === 'one' && root.querySelector('#pr-nt') && root.querySelector('#pr-nt').value) return; if (scr !== 'new') draw(); }, () => { failed = 'Нет связи. Список может быть неполным.'; if (scr === 'list') draw(); });
}
function close(quiet) { if (stop) stop(); stop = null; if (root) root.remove(); root = null; if (!quiet && api && api.onClose) api.onClose(); }
G.PayRequest = { mount, close };
})(window);
