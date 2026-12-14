/* Mobile section launcher and an explicitly local advance-request prototype.
 * Real service/Core data use existing authenticated APIs. This file grants no permissions.
 * Advance requests never call payment, notification or workflow endpoints.
 */
(() => {
  'use strict';
  const initialHash = window.entryxInitialHash ?? location.hash;
  const q = new URLSearchParams(location.search);
  const state = {roles: [], user: {}, key: q.get('agent') || '', core: null, service: null,
    visits: null, config: null, filter: 'all', rejection: false, draft: {}, files: [], error: '', loadError: ''};
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const paths = {
    home:'M3 10 12 3l9 7v10H3Z M9 20v-7h6v7',
    funnel:'M3 4h18l-7 9v6l-4 2v-8Z',
    service:'m14 6 4-3 3 3-3 4-4-1-8 12-3-3 9-10Z',
    install:'M4 21V3h16v18 M8 21V7h8v14 M12 14h1',
    requests:'M6 3h9l4 4v14H5V3Z M9 11h6 M9 15h6',
    back:'m15 6-6 6 6 6', plus:'M12 5v14 M5 12h14',
    send:'M12 19V5 M5 12l7-7 7 7', spark:'m12 3 2 6 6 2-6 2-2 6-2-6-6-2 6-2Z',
    file:'M14 3H6v18h12V7Z M14 3v5h5', check:'m5 12 4 4 10-10', bell:'M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9 M10 21h4', arrow:'m9 6 6 6-6 6'
  };
  const icon = name => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name] || paths.requests}"/></svg>`;
  const money = n => new Intl.NumberFormat('ru-RU', {maximumFractionDigits:2}).format(n) + ' ₸';
  const quantity = (n,forms) => n+' '+forms[n%10===1&&n%100!==11?0:n%10>=2&&n%10<=4&&(n%100<12||n%100>14)?1:2];
  const date = (v, time = false) => new Date(v).toLocaleString('ru-RU', time ? {day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'} : {day:'numeric',month:'long'});
  const role = () => state.roles.find(r => r.key === state.key) || {};
  const actor = () => state.user.admin ? state.key : state.user.login;
  const name = () => state.user.admin ? role().people?.[0] || state.user.name : state.user.name;
  const storageKey = () => 'entryx.advance-demo.v1.' + encodeURIComponent(state.user.login || '');
  function records() { try { return JSON.parse(localStorage.getItem(storageKey()) || '[]'); } catch { return []; } }
  function save(rows) { localStorage.setItem(storageKey(), JSON.stringify(rows)); }
  const terminal = r => ['paid','rejected','withdrawn'].includes(r.status);
  const approver = r => !terminal(r) && ((r.step === 0 && state.key === 'rukovoditel') || (r.step > 0 && state.key === 'finance'));
  const visible = () => records().filter(r => r.author === actor() || approver(r) || r.decisions?.some(d => d.actor === actor()));
  const pending = () => visible().filter(approver);
  function status(r) {
    return ({paid:'Выплачено',rejected:'Отклонена',withdrawn:'Отозвана'})[r.status] ||
      ['На согласовании у Жени','На согласовании у Мадины','Согласовано, ждите выплату'][r.step];
  }
  async function get(path) {
    const r = await fetch(path);
    if (!r.ok) throw Error(r.status === 403 ? 'Раздел недоступен вашей роли' : 'Не удалось загрузить данные');
    return r.json();
  }
  function access() {
    const selected = role(), service = selected.section === 'service';
    const coreRoles = state.roles.filter(r => r.section !== 'service');
    const alex = /александр/i.test(name() || '');
    const lead = state.roles.find(r => r.key === 'service-lead');
    const tech = state.roles.find(r => r.section === 'service' && r.key !== 'service-lead' && r.people?.some(p => /александр/i.test(p)));
    let serviceRole = service ? selected : ['rukovoditel','biot'].includes(state.key) ? lead : state.key === 'montazh' ? tech : null;
    // Only offer navigation to roles actually returned by the server. Never invent role permissions.
    const core = !service ? selected : state.user.admin && (selected.key === 'service-lead' || alex) ? coreRoles.find(r => r.key === (alex ? 'montazh' : 'biot')) : null;
    return {core, service:serviceRole, install:['montazh','rukovoditel'].includes(state.key) || (service && alex)};
  }
  function url(path, key, hash) {
    const u = new URL(path, location.origin); if (key) u.searchParams.set('agent', key);
    if (hash === 'today') u.searchParams.set('section', path === '/service' ? 'service' : 'funnel');
    u.hash = hash || ''; return u.pathname + u.search + u.hash;
  }
  const homeURL = () => url(location.pathname.startsWith('/service') ? '/service' : '/app', state.key, 'home');

  // One persistent header for every mobile view. Page rendering never replaces it.
  class EntryxAppHeader extends HTMLElement {
    connectedCallback() {
      if(this.firstElementChild)return;
      this.innerHTML=`<header class="mobile-top"><a class="mobile-logo" href="#home" aria-label="На главный экран">${icon('spark')}</a><div class="mobile-top-actions"><details class="mobile-profile"><summary aria-label="Выбор роли"><span class="mobile-avatar" aria-hidden="true">Э</span><span class="mobile-person"><b data-header-name>Сотрудник</b><small data-header-role>Entryx</small></span><span class="mobile-counter"><span class="mobile-badge" data-header-count></span><span class="mobile-chevron">⌄</span></span></summary><div class="mobile-profile-menu"><p>Выбор роли</p><div data-header-roles></div><div data-header-tools></div><button data-header-logout>Выйти</button></div></details><a class="mobile-notifications-button" href="#inbox" aria-label="Уведомления" title="Уведомления">${icon('bell')}</a></div></header>`;
      this.querySelector('[data-header-logout]').addEventListener('click',async()=>{await fetch('/api/logout',{method:'POST'});location.assign('/login');});
      this.addEventListener('keydown',e=>{if(e.key==='Escape')this.querySelector('details').open=false;});
      this.update();
    }
    update() {
      if(!this.firstElementChild)return;
      const r=role(),a=access(),servicePage=location.pathname.startsWith('/service');
      const displayName=state.headerName||name()||'Сотрудник';
      this.querySelector('[data-header-name]').textContent=displayName;
      this.querySelector('[data-header-role]').textContent=(r.roles||[r.title||'Entryx']).join(', ');
      this.querySelector('.mobile-avatar').textContent=displayName[0];
      this.querySelector('.mobile-avatar').classList.toggle('is-service',r.section==='service');
      this.querySelector('.mobile-logo').href=homeURL();
      const count=(state.headerCount??(state.core?.tasks?.length||state.visits?.items?.length||0))+pending().length;
      const badge=this.querySelector('[data-header-count]');badge.textContent=count||'';
      this.querySelector('.mobile-counter').classList.toggle('has-count',count>0);
      const inbox=servicePage&&a.service?url('/service',a.service.key,'inbox'):a.core?url('/app',a.core.key,'inbox'):a.service?url('/service',a.service.key,'inbox'):null;
      const bell=this.querySelector('.mobile-notifications-button');bell.href=inbox||'#home';
      bell.toggleAttribute('aria-disabled',!inbox);
      if(['#inbox','#notif'].includes(location.hash))bell.setAttribute('aria-current','page');else bell.removeAttribute('aria-current');
      const signature=JSON.stringify([state.roles,state.key,state.user.admin]);
      if(this.roleSignature!==signature){
        this.roleSignature=signature;
        this.querySelector('[data-header-roles]').innerHTML=state.roles.map(r=>`<a href="${esc(url('/app',r.key,'home'))}" ${r.key===state.key?'aria-current="page"':''}><b>${esc(r.people?.join(', ')||r.title)}</b><small>${esc(r.roles?.join(', ')||'')}</small></a>`).join('');
        this.querySelector('[data-header-tools]').innerHTML=(state.user.admin?'<a href="/staff">Сотрудники и назначения</a><a href="/step-feedback">Сообщения о проблемах</a><a href="/sales/register">Сводная продаж и реестр</a><a href="/">Трекер проектов</a><a href="/analytics">Аналитика</a><a href="/tasks">Задачи процесса</a>':'')+(a.service?.key==='service-lead'?`<a href="${esc(url('/service',a.service.key,'new-task'))}">Создать задачу сервиса</a>`:'');
      }
    }
  }
  if(!customElements.get('entryx-app-header'))customElements.define('entryx-app-header',EntryxAppHeader);
  const updateHeader=()=>document.querySelector('entryx-app-header')?.update();
  function header(back,title) {
    return back?`<div class="mobile-page-title"><button data-mobile-back aria-label="Назад">${icon('back')}</button><div><h1>${esc(title)}</h1><p>${title==='Заявки'?'Бухгалтерия и HR':'Бухгалтерия · аванс'}</p></div></div>`:'';
  }
  function tile(kind, title, copy, count, attention, href, wide, disabled = false) {
    return `<${disabled?'div':'a'} class="mobile-tile ${kind} ${wide?'wide':''}" ${disabled?'aria-disabled="true"':`href="${esc(href)}"`}><div class="mobile-tile-top"><span class="mobile-tile-icon">${icon(kind)}</span><span>${disabled?'<em>Скоро</em>':esc(count)}</span></div><div><h2>${title}</h2><p>${copy}</p></div><strong>${disabled?'Раздел готовится к запуску':`<i></i>${esc(attention)}`}</strong></${disabled?'div':'a'}>`;
  }
  function home() {
    const a = access(), tiles = [], tasks = state.core?.tasks || [], projects = state.core?.projects || [];
    const visits = state.visits?.items || [], waiting = pending(), hot = tasks.filter(t => t.hot).length;
    const summary = state.service, serviceLead = a.service?.key === 'service-lead';
    const count = Number(!!a.core) + Number(!!a.service) + Number(a.install) + 1, wide = count < 4;
    const serviceTile = a.service ? tile('service','Сервис',serviceLead?'Все заявки, назначения, гарантии':'Выезды к жильцам, ремонт, фотоотчёты',serviceLead?(summary?summary.active+' активных':'Заявки сервиса'):(state.visits?visits.length+' выездов':'Мои выезды'),serviceLead?(summary?summary.new+' новых заявок':'Открыть заявки'):(visits.length?'План выездов на сегодня':'На сегодня выездов нет'),url('/service',a.service.key,'today'),serviceLead || (wide && !a.core)) : null;
    if (serviceLead) tiles.push(serviceTile);
    if (a.core) tiles.push(tile('funnel','Воронка','Сделки по ЖК: спецификация, договор, отгрузка, оплата',state.core?quantity(projects.length,['сделка','сделки','сделок']):'Сделки по ЖК',state.core?`${quantity(tasks.length,['дело','дела','дел'])} сегодня${hot?' · '+hot+' срочно':''}`:'Открыть свои задачи',url('/app',a.core.key,'today'),wide && !serviceLead));
    if (a.install) tiles.push(tile('install','Монтаж','Монтаж дверей на объектах','','','',false,true));
    if (serviceTile && !serviceLead) tiles.push(serviceTile);
    const mine = visible().filter(r => !terminal(r));
    tiles.push(tile('requests','Заявки','Аванс, счета, отпуск, компенсации',mine.length?mine.length+' в работе':'Личные заявки',waiting.length?'Ждёт вашего решения · '+waiting.length:'Аванс — на согласование',url(location.pathname,state.key,'requests'),false));
    const today = [
      ...waiting.map(r => ({kind:'requests',label:'Заявки',text:`${r.step === 2?'Выплата':'Аванс'}: ${r.authorName} · ${money(r.amount)}`,href:'#request/'+r.id})),
      ...visits.map(r => ({kind:'service',label:'Сервис',text:[r.service?.visit_at?new Date(r.service.visit_at).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit',timeZone:'Asia/Almaty'}):'',r.complex?.name,r.service?.defect||r.problem].filter(Boolean).join(' · '),href:url('/service',a.service?.key,r.id)})),
      ...tasks.slice().sort((x,y)=>Number(y.hot)-Number(x.hot)).map(t => ({kind:'funnel',label:'Воронка',text:t.deal+' · '+t.title,href:url('/app',a.core?.key,'deal='+t.deal_id)}))
    ].slice(0,3);
    const now = new Date(), hour = now.getHours(), greeting = hour < 12?'Доброе утро':hour < 18?'Добрый день':'Добрый вечер';
    return `${header()}<main class="mobile-home"><div class="mobile-greeting"><p>${esc(now.toLocaleDateString('ru-RU',{weekday:'long',day:'numeric',month:'long'}))}</p><h1>${greeting}, ${esc(name() || 'коллега')}</h1></div><div class="mobile-tiles">${tiles.join('')}</div><section class="mobile-today"><h2>Сегодня по всем разделам</h2>${today.map(t=>`<a class="mobile-today-item ${t.kind}" href="${esc(t.href)}"><i></i><span><small>${t.label}</small><b>${esc(t.text)}</b></span>${icon('arrow')}</a>`).join('') || `<div class="mobile-all-done"><span>${icon('check')}</span><b>На сегодня всё спокойно</b><p>${state.loadError?'Часть данных сейчас недоступна. Откройте нужный раздел, чтобы повторить загрузку.':'Новые дела появятся здесь, когда понадобится ваше участие.'}</p></div>`}</section><form class="mobile-ask" id="mobile-ask"><input name="question" aria-label="Спросите что угодно" placeholder="${a.core?'Спросите что угодно':'Выберите раздел, чтобы задать вопрос'}" ${a.core?'':'disabled'}><button aria-label="Отправить вопрос" ${a.core?'':'disabled'}>${icon('send')}</button></form></main>`;
  }
  const prototypeNote = () => '<p class="mobile-prototype">Прототип · заявки сохраняются в этом браузере. Реальные согласования, выплаты и пуши не отправляются.</p>';
  function progress(r) { return `<span class="mobile-progress ${r.status==='rejected'?'rejected':''}">${[0,1,2].map(i=>`<i class="${r.status==='paid'||i<r.step?'done':!terminal(r)&&i===r.step?'now':''}"></i>`).join('')}</span>`; }
  function requests() {
    const rows = visible().slice().reverse(), counts = {all:rows.length,active:rows.filter(r=>!terminal(r)).length,closed:rows.filter(terminal).length};
    return `${header(true,'Заявки')}<main class="mobile-requests">${prototypeNote()}<a class="mobile-primary request-new" href="#request-new">${icon('plus')}Новая заявка</a><div class="mobile-request-filters">${Object.entries({all:'Все',active:'В работе',closed:'Закрытые'}).map(([k,v])=>`<button data-request-filter="${k}" aria-pressed="${state.filter===k}">${v} · ${counts[k]}</button>`).join('')}</div><div class="mobile-request-list">${rows.filter(r=>state.filter==='all'||(state.filter==='closed'?terminal(r):!terminal(r))).map(r=>`<a href="#request/${r.id}" class="mobile-request-card"><div><small>Бухгалтерия · Аванс</small><time>${esc(date(r.created))}</time></div><h2>Аванс ${esc(money(r.amount))}</h2>${r.author!==actor()?`<p>${esc(r.authorName)}</p>`:''}${progress(r)}<p class="mobile-request-status ${r.status}"><i></i>${esc(status(r))}${r.reason?' · '+esc(r.reason):''}</p></a>`).join('')||'<div class="mobile-empty"><b>Заявок пока нет</b><p>Создайте заявку на аванс — её маршрут появится здесь.</p></div>'}</div></main>`;
  }
  function types() {
    const groups = [['Бухгалтерия',[['Аванс','Часть зарплаты заранее'],['Деньги под отчёт','На покупки и поездки'],['Оплата счёта','Поставщику или подрядчику'],['Компенсация','Вернуть потраченное, с чеком']]],['HR',[['Отпуск','Даты и замена'],['Больничный','Даты и лист'],['Справка','С места работы, 2-НДФЛ'],['Командировка','Куда, даты, расходы']]]];
    return `${header(true,'Новая заявка')}<main class="mobile-requests">${prototypeNote()}<p class="mobile-muted">Выберите тип</p>${groups.map(([name,rows])=>`<section class="mobile-type-group"><h2>${name}</h2>${rows.map(([name,copy])=>name==='Аванс'?`<a class="mobile-type" href="#request-form"><span class="mobile-type-icon">${icon('requests')}</span><span><b>${name}</b><small>${copy}</small></span>${icon('arrow')}</a>`:`<button class="mobile-type" disabled><span class="mobile-type-icon">${icon('requests')}</span><span><b>${name}</b><small>${copy}</small></span><em>Скоро</em></button>`).join('')}</section>`).join('')}<section class="mobile-other"><h2>Другое</h2><b>Не нашли нужный тип?</b><p>Определение типа заявки по описанию появится позже.</p><textarea disabled placeholder="Опишите своими словами"></textarea></section></main>`;
  }
  function routeBlock() { return `<section class="mobile-route"><h2>Кто согласует</h2>${[['Женя','руководитель'],['Мадина','финансовый директор'],['Мадина','выплата']].map(([n,r],i)=>`<div><span>${i+1}</span><p><b>${n}</b><small>${r}</small></p></div>`).join('')}<p class="mobile-muted">Маршрут подставляется по типу заявки</p></section>`; }
  function form() {
    const d = state.draft;
    return `${header(true,'Аванс')}<main class="mobile-requests">${prototypeNote()}<form id="mobile-advance-form" class="mobile-advance-form"><label>Сумма, ₸<input name="amount" type="number" inputmode="decimal" min="1" max="100000000" step="0.01" required value="${esc(d.amount||'')}" placeholder="150 000"></label><label>Комментарий<textarea name="purpose" required maxlength="2000" placeholder="На что нужны деньги">${esc(d.purpose||'')}</textarea></label><label>Когда нужны деньги<input name="due" type="date" required value="${esc(d.due||'')}" min="${new Date().getFullYear()}-${String(new Date().getMonth()+1).padStart(2,'0')}-${String(new Date().getDate()).padStart(2,'0')}"></label><label class="mobile-file-button">${icon('plus')}Файл, если нужно<input id="mobile-advance-files" type="file" multiple accept="image/*,.pdf,.doc,.docx,.xls,.xlsx"></label><div id="mobile-advance-file-list">${fileList()}</div>${routeBlock()}<p class="mobile-form-error" role="alert" id="mobile-advance-error">${esc(state.error)}</p><button class="mobile-primary" type="submit">Отправить на согласование</button></form></main>`;
  }
  function fileList() { return state.files.map((f,i)=>`<span class="mobile-selected-file">${icon('file')}<span>${esc(f.name)}</span><button type="button" data-remove-advance-file="${i}" aria-label="Убрать ${esc(f.name)}">×</button></span>`).join(''); }
  const db = () => new Promise((resolve,reject)=>{const r=indexedDB.open('entryx-advance-preview',1);r.onupgradeneeded=()=>r.result.createObjectStore('files');r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(Error('Не удалось сохранить файл в браузере'));});
  async function filesTransaction(action, key, value) {
    const store = await db();
    try { return await new Promise((resolve,reject)=>{const tx=store.transaction('files',action==='get'?'readonly':'readwrite'),s=tx.objectStore('files'),r=action==='get'?s.get(key):s.put(value,key);tx.oncomplete=()=>resolve(r.result);tx.onerror=()=>reject(Error('Не удалось сохранить вложения'));tx.onabort=()=>reject(Error('Не удалось сохранить вложения'));}); }
    finally { store.close(); }
  }
  function detail(id) {
    const r = visible().find(x=>x.id===id);
    if (!r) return `${header(true,'Заявка')}<main class="mobile-requests"><div class="mobile-empty"><b>Заявка недоступна</b><p>Выберите свою заявку или заявку, которая ждёт вашего решения.</p></div></main>`;
    const stages = ['Согласование руководителя','Согласование финдира','Выплата'];
    const canDecide = approver(r), canWithdraw = r.author===actor()&&!terminal(r)&&r.step<2;
    return `${header(true,'Аванс '+money(r.amount))}<main class="mobile-requests">${prototypeNote()}<p class="mobile-muted">Бухгалтерия · № З-${esc(r.number)}</p><section class="mobile-now ${r.status}"><small>${terminal(r)?'Результат':'Сейчас'}</small><h2>${esc(status(r))}</h2>${progress(r)}<p>${r.status==='rejected'?esc(r.reason):r.status==='paid'?'Все согласования завершены. Выплата отмечена в прототипе.':r.step===2?'Ожидается отметка Мадины о выплате.':'Женя → Мадина → выплата'}</p></section><section class="mobile-request-info"><h2>${esc(r.authorName)}</h2><p>${esc(r.purpose)}</p><span>Деньги нужны ${esc(date(r.due+'T12:00:00'))}</span>${(r.files||[]).map((f,i)=>`<button class="mobile-attachment" data-advance-file="${r.id}:${i}">${icon('file')}${esc(f.name)}</button>`).join('')}</section><ol class="mobile-timeline"><li class="done"><span>${icon('check')}</span><div><b>Заявка создана</b><small>${esc(r.authorName)} · ${esc(date(r.created,true))}</small></div></li>${stages.map((s,i)=>{const decision=r.decisions.find(d=>d.step===i),done=decision?.action==='approve'||decision?.action==='pay',active=!terminal(r)&&i===r.step;return `<li class="${done?'done':active?'now':decision?.action==='reject'?'rejected':''}"><span>${done?icon('check'):i+1}</span><div><b>${s}</b><small>${i===0?'Женя':'Мадина'} · ${decision?esc(date(decision.at,true)):active?'сейчас':'после предыдущего шага'}</small>${decision?.comment?`<p>«${esc(decision.comment)}»</p>`:''}</div></li>`;}).join('')}</ol>${canDecide?`<section class="mobile-approval"><h2>${r.step===2?'Выплата':'Ждёт вашего решения'}</h2><div class="mobile-approval-actions"><button class="mobile-primary" data-advance-action="${r.step===2?'pay':'approve'}" data-id="${r.id}">${r.step===2?'Выплачено':'Согласовать'}</button>${r.step<2?`<button class="mobile-secondary danger" data-advance-reject="${r.id}">Отклонить</button>`:''}</div>${state.rejection?`<form id="mobile-reject-form" data-id="${r.id}"><label>Причина отказа<textarea name="reason" required maxlength="2000" placeholder="Объясните причину сотруднику"></textarea></label><button class="mobile-primary danger" type="submit">Отклонить заявку</button></form>`:''}</section>`:''}${canWithdraw?`<button class="mobile-secondary mobile-withdraw" data-advance-action="withdraw" data-id="${r.id}">Отозвать заявку</button>`:''}<p class="mobile-form-error" role="alert">${esc(state.error)}</p></main>`;
  }
  let root;
  function render() {
    updateHeader();
    if (!root) return;
    const hash=location.hash;
    const show=location.pathname!=='/service/business'&&(hash==='#home'||hash.startsWith('#request')||(!hash&&!q.get('section')));
    root.hidden=!show;document.body.classList.toggle('mobile-shell-open',show);
    document.querySelectorAll('body>.top,body>.stage,body>.service-shell').forEach(el=>{el.inert=show;el.setAttribute('aria-hidden',String(show));});
    if(!show)return;
    root.innerHTML=hash==='#requests'?requests():hash==='#request-new'?types():hash==='#request-form'?form():hash.startsWith('#request/')?detail(hash.slice(9)):home();
    root.scrollTop=0;
  }
  function transition(id, action, comment='') {
    const rows=records(),r=rows.find(x=>x.id===id);
    if(!r||!visible().some(x=>x.id===id)||terminal(r))return;
    if(action==='withdraw'){if(r.author!==actor()||r.step>=2)return;r.status='withdrawn';}
    else {
      if(!approver(r)||action==='pay'&&r.step!==2||action==='approve'&&r.step>1)return;
      if(action==='reject'&&!comment.trim())return;
      r.decisions.push({step:r.step,actor:actor(),at:new Date().toISOString(),action,comment:comment.trim()});
      if(action==='reject'){r.status='rejected';r.reason=comment.trim();}
      else if(action==='pay')r.status='paid';else r.step++;
    }
    save(rows);state.rejection=false;state.error='';render();
  }
  async function hydrate() {
    const a=access(),work=[];
    if(a.core)work.push(get('/api/me?agent='+encodeURIComponent(a.core.key)).then(d=>state.core=d).catch(()=>state.loadError='Дела недоступны'));
    if(a.service){const suffix='?agent='+encodeURIComponent(a.service.key);work.push(get('/api/service/config'+suffix).then(d=>state.config=d).catch(()=>{}));
      if(a.service.key==='service-lead')work.push(get('/api/service/visits/today'+suffix).then(d=>state.visits=d).catch(()=>state.loadError='Выезды недоступны'));
      else work.push(get('/api/service/requests?status=active&agent='+encodeURIComponent(a.service.key)).then(d=>{
        const today=d.day?.date||new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Almaty',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
        state.visits={items:d.items.filter(r=>!['completed','closed','cancelled'].includes(r.service?.phase||r.status)&&r.service?.visit_at&&new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Almaty',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(r.service.visit_at))<=today)};
      }).catch(()=>state.loadError='Выезды недоступны'));
      if(a.service.key==='service-lead')work.push(get('/api/service/summary'+suffix).then(d=>state.service=d).catch(()=>state.loadError='Показатели недоступны'));
    }
    await Promise.all(work);updateHeader();if(location.hash==='#home'||(!location.hash&&!q.get('section')))render();
  }
  async function boot() {
    if(!['/app','/service','/service/business'].includes(location.pathname))return;
    try {
      [state.user,state.roles]=await Promise.all([get('/api/whoami'),get('/api/agents')]);
      let preferred=state.key;
      if(!preferred){try{preferred=localStorage.getItem('entryx.agent')||'manager';}catch{preferred='manager';}}
      state.key=state.roles.some(r=>r.key===preferred)?preferred:state.roles[0]?.key||'';
      root=document.createElement('div');root.id='entryx-mobile-shell';root.className='mobile-shell';root.hidden=true;document.body.append(root);
      updateHeader();
      if(location.pathname!=='/service/business'&&(initialHash.startsWith('#request')||initialHash==='#home'||(!initialHash&&!q.get('section'))))history.replaceState(null,'',initialHash||'#home');
      render();if(location.pathname!=='/service/business')hydrate();
    }catch(e){console.warn('Главный экран:',e.message);}
  }
  document.addEventListener('click',async e=>{
    const el=e.target.closest('button');if(!el||!root?.contains(el))return;
    if(el.hasAttribute('data-mobile-logout')){await fetch('/api/logout',{method:'POST'});location.assign('/login');}
    if(el.hasAttribute('data-mobile-back')){state.error='';state.rejection=false;location.hash=location.hash==='#requests'?'home':location.hash==='#request-form'?'request-new':'requests';}
    if(el.dataset.requestFilter){state.filter=el.dataset.requestFilter;render();}
    if(el.hasAttribute('data-remove-advance-file')){state.files.splice(Number(el.dataset.removeAdvanceFile),1);document.getElementById('mobile-advance-file-list').innerHTML=fileList();}
    if(el.dataset.advanceAction){try{transition(el.dataset.id,el.dataset.advanceAction);}catch{state.error='Не удалось сохранить изменение в браузере';render();}}
    if(el.dataset.advanceReject){state.rejection=true;render();root.querySelector('textarea')?.focus();}
    if(el.dataset.advanceFile){
      try{const [id,index]=el.dataset.advanceFile.split(':'),file=await filesTransaction('get',storageKey()+':'+id+':'+index);if(!file)throw Error('Файл недоступен в этом браузере');const u=URL.createObjectURL(file);const a=document.createElement('a');a.href=u;a.download=file.name;a.click();setTimeout(()=>URL.revokeObjectURL(u),30000);}
      catch(err){state.error=err.message;render();}
    }
  });
  document.addEventListener('input',e=>{if(e.target.closest('#mobile-advance-form')&&e.target.name)state.draft[e.target.name]=e.target.value;});
  document.addEventListener('change',e=>{
    if(e.target.id!=='mobile-advance-files')return;
    const files=[...e.target.files];e.target.value='';
    if(state.files.length+files.length>5||files.some(f=>f.size>10*1024*1024)){document.getElementById('mobile-advance-error').textContent='До 5 файлов, каждый не больше 10 МБ';return;}
    state.files.push(...files);document.getElementById('mobile-advance-file-list').innerHTML=fileList();
  });
  document.addEventListener('submit',async e=>{
    if(!root?.contains(e.target))return;
    e.preventDefault();e.stopImmediatePropagation();
    const f=e.target;
    if(f.id==='mobile-ask'){const value=f.elements.question.value.trim(),a=access();if(value&&a.core){const u=new URL(url('/app',a.core.key,'achat'),location.origin);u.searchParams.set('question',value);location.assign(u.pathname+u.search+u.hash);}return;}
    if(f.id==='mobile-reject-form'){try{transition(f.dataset.id,'reject',f.elements.reason.value);}catch{state.error='Не удалось сохранить решение';render();}return;}
    if(f.id!=='mobile-advance-form')return;
    const d=Object.fromEntries(new FormData(f)),amount=Number(d.amount),button=f.querySelector('[type=submit]');
    if(!Number.isFinite(amount)||amount<=0||!d.purpose.trim()||!d.due)return;
    button.disabled=true;
    try{
      const id=crypto.randomUUID();
      await Promise.all(state.files.map((file,i)=>filesTransaction('put',storageKey()+':'+id+':'+i,file)));
      const rows=records();rows.push({id,number:String(rows.length+1).padStart(4,'0'),author:actor(),authorName:name(),amount,purpose:d.purpose.trim(),due:d.due,created:new Date().toISOString(),status:'active',step:0,decisions:[],files:state.files.map(f=>({name:f.name,type:f.type,size:f.size}))});
      save(rows);state.files=[];state.draft={};state.error='';location.hash='request/'+id;
    }catch(err){document.getElementById('mobile-advance-error').textContent='Не удалось сохранить заявку. '+err.message;button.disabled=false;}
  },true);
  window.addEventListener('hashchange',()=>{state.error='';state.rejection=false;render();if(location.hash==='#home')hydrate();});
  window.addEventListener('storage',e=>{if(e.key===storageKey())render();});
  window.addEventListener('entryx:header-update',e=>{if(e.detail.agent!==state.key)return;if(e.detail.count!=null)state.headerCount=e.detail.count;if(e.detail.name)state.headerName=e.detail.name;updateHeader();});
  document.addEventListener('click',e=>{const h=document.querySelector('entryx-app-header'),d=h?.querySelector('details');if(d?.open&&!h.contains(e.target))d.open=false;});
  window.EntryxMobile={render};
  boot();
})();
