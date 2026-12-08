'use strict';
const labels={open:'Новая',in_progress:'В работе',closed:'Закрыта',cancelled:'Отменена',deferred:'Отложена'};
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const title=r=>r.title||r.work_type||r.problem||r.work_detail||'Сервисная заявка';
const date=s=>{if(!s)return 'Не указан';const d=new Date(s);return Number.isNaN(d.getTime())?s:d.toLocaleDateString('ru-RU');};
const place=r=>[r.complex?.name,r.apartment?.number?'кв. '+r.apartment.number:'',r.city||r.complex?.city,r.address||r.complex?.address].filter(Boolean).join(', ');
const status=r=>{const phase=r.service?serviceWorkflowUI.phase(r):r.status;return `<span class="service-status ${esc(phase)}">${esc(serviceWorkflowUI.names[phase]||labels[phase]||phase)}</span>`;};
const content=document.getElementById('content'), message=document.getElementById('message'), main=document.getElementById('main');
let serviceIdentity={role:'lead',name:'Руководитель'},serviceDay=null;
let filter='active',items=[],hasMore=false,current=null,generation=0,busy=false,configured=false,readOnly=false,view='requests',newTaskId=null,taskDraft=null;
const params=new URLSearchParams(location.search),agent=params.get('agent');
let serviceAgent=agent?.startsWith('service-')?agent:'',serviceSource='doorapp';
document.querySelectorAll('[data-crm-link]').forEach(a=>{if(agent){const u=new URL(a.href);u.searchParams.set('agent',agent);a.href=u.pathname+u.search+u.hash;}});
async function api(path,options){
  const roleQuery=serviceAgent?(path.includes('?')?'&':'?')+'agent='+encodeURIComponent(serviceAgent):'';
  const r=await fetch('/api/service/'+path+roleQuery,options);
  if(r.status===401){location.assign('/login?next='+encodeURIComponent(location.pathname+location.search+location.hash));throw Error('Войдите в приложение');}
  const data=await r.json();
  if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:'Не удалось выполнить действие');
  return data;
}
const serviceLink=path=>path+(serviceAgent?(path.includes('?')?'&':'?')+'agent='+encodeURIComponent(serviceAgent):'');
const switchHTML=()=>`<div class="service-switch"><a href="#" ${view==='requests'?'aria-current="page"':''}>Заявки</a><a href="#tasks" ${view==='tasks'?'aria-current="page"':''}>Задачи сервиса</a>${serviceIdentity.role==='lead'?`<a href="${esc(serviceLink('/service/business'))}">ЖК и аналитика</a>`:''}</div>`;
function renderList(){
  if(view==='requests'){serviceRequestUI.renderList();return;}
  content.innerHTML=`<h1>Сервис</h1><p class="service-sub">${view==='tasks'?'Самостоятельные задачи сервиса':'Заявки на обслуживание и ремонт'}</p>${switchHTML()}
    <div class="service-filters" aria-label="Статус заявок">${Object.entries(view==='tasks'?{active:'Активные',open:'Новые',in_progress:'В работе',closed:'Закрытые',all:'Все'}:{active:'Активные',open:'Новые',in_progress:'В работе',deferred:'Отложенные',closed:'Закрытые',all:'Все'}).map(([k,v])=>`<button data-filter="${k}" aria-pressed="${filter===k}">${v}</button>`).join('')}</div>
    <div class="service-list">${items.length?items.map(r=>`<button class="service-card" ${view==='tasks'?'data-task':'data-request'}="${esc(r.id)}"><span class="service-meta">${status(r)}${r.urgency==='urgent'?'<span class="service-urgent">Срочно</span>':''}<span>${view==='tasks'?'Задача сервиса':r.type==='warranty'?'Гарантийная':r.type==='paid'?'Платная':esc(r.type)}</span></span><h2>${esc(title(r))}</h2><span class="service-meta">${esc(view==='tasks'?(r.assignee||'Исполнитель не указан'):(place(r)||'Адрес не указан'))}</span><span class="service-meta">Плановая дата: ${esc(date(view==='tasks'?r.due_date:r.planned_date))}</span></button>`).join(''):`<div class="service-empty"><b>${view==='tasks'?'Задач пока нет':'Заявок пока нет'}</b>${view==='tasks'?'Нажмите «Создать задачу», чтобы добавить первую.':'Здесь появятся заявки с выбранным статусом.'}</div>`}</div>
    ${hasMore?'<button class="service-button" id="more" style="margin-top:16px">Показать ещё</button>':''}`;
}
async function loadList(append=false){
  const g=++generation;current=null;main.setAttribute('aria-busy','true');message.textContent='';
  if(!append)content.innerHTML='<div class="service-empty">Загружаю заявки…</div>';
  const stageFilter=view==='requests'&&serviceIdentity.role==='lead'&&filter.startsWith('phase:');
  try{if(view==='requests'&&serviceIdentity.role==='lead'&&filter==='active')return await serviceRequestUI.loadDashboard(g);
    const data=await api((view==='tasks'?'tasks':'requests')+'?status='+encodeURIComponent(stageFilter?'all':filter)+(stageFilter?'&phase='+encodeURIComponent(filter.slice(6)):'')+'&offset='+(append?items.length:0));if(g!==generation)return;items=append?[...items,...data.items]:data.items;hasMore=data.has_more;serviceDay=data.day||null;renderList();return true;}
  catch(e){if(g!==generation)return;message.textContent=e.message;if(!append)content.innerHTML='<div class="service-empty"><b>Не удалось загрузить список</b><button class="service-button" data-retry>Повторить</button></div>';return false;}
  finally{if(g===generation)main.setAttribute('aria-busy','false');}
}
function renderDetail(data){serviceRequestUI.renderDetail(data);}
async function loadDetail(id){
  const g=++generation;main.setAttribute('aria-busy','true');message.textContent='';content.innerHTML='<div class="service-empty">Загружаю карточку…</div>';
  try{const data=await api('requests/'+encodeURIComponent(id));if(g===generation)renderDetail(data);}
  catch(e){if(g===generation){message.textContent=e.message;content.innerHTML='<button class="service-button" data-back>← Все заявки</button>';}}
  finally{if(g===generation)main.setAttribute('aria-busy','false');}
}
async function changeStatus(next){
  if(busy||!current)return;busy=true;const id=current.id;message.textContent='';
  content.querySelectorAll('button').forEach(b=>b.disabled=true);
  try{await api('requests/'+encodeURIComponent(id)+'/status',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({status:next,expected_updated_at:current.updated_at})});await loadDetail(id);}
  catch(e){message.textContent=e.message;}
  finally{busy=false;content.querySelectorAll('button').forEach(b=>b.disabled=false);}
}
let serviceNotifications=[];
async function loadServiceNotifications(append=false){
  const g=++generation;current=null;main.setAttribute('aria-busy','true');message.textContent='';
  if(!append)content.innerHTML='<div class="service-empty">Загружаю уведомления…</div>';
  try{
    const data=await api('notifications?offset='+(append?serviceNotifications.length:0));if(g!==generation)return;
    serviceNotifications=append?[...serviceNotifications,...data.items]:data.items;
    content.innerHTML=`<h1>Уведомления</h1><p class="service-sub">Изменения по ${serviceIdentity.role==='technician'?'вашим выездам':'заявкам сервиса'}</p><div class="service-list service-notifications">${serviceNotifications.map(n=>`<button class="service-card" data-request="${esc(n.request_id)}"><small>${esc(serviceWorkflowUI.when(n.at))}</small><p>${esc(n.body)}</p><span class="service-card-open">Открыть заявку →</span></button>`).join('')||'<div class="service-empty"><b>Пока нет уведомлений</b>Здесь появятся назначения и изменения заявок.</div>'}</div>${data.has_more?'<button class="service-button service-more" data-more-notifications>Показать ещё</button>':''}`;
    return true;
  }catch(e){if(g===generation){message.textContent=e.message;content.innerHTML='<button class="service-button" data-retry>Повторить</button>';}return false;}
  finally{if(g===generation)main.setAttribute('aria-busy','false');}
}
function selectedId(){const h=location.hash.slice(1);return /^[0-9a-f-]{36}$/i.test(h)?h:null;}
function refresh(){
  if(busy)return;
  const hash=location.hash.slice(1);
  document.querySelectorAll('.service-nav a').forEach(el=>{if(new URL(el.href).hash===(hash==='inbox'?'#inbox':''))el.setAttribute('aria-current','page');else el.removeAttribute('aria-current');});
  if(hash==='inbox')return loadServiceNotifications();
  if(serviceIdentity.role==='technician'&&(hash==='tasks'||hash==='new-task'||hash.startsWith('task/'))){location.hash='';return;}
  if(hash==='new-task'){if(!document.getElementById('create-task-form'))renderTaskForm();return;}
  const match=/^task\/([0-9a-f-]{36})$/i.exec(hash);
  if(match){view='tasks';return loadTask(match[1]);}
  const nextView=hash==='tasks'?'tasks':'requests';
  if(nextView!==view){view=nextView;filter='active';}
  const id=selectedId();return id?loadDetail(id):loadList();
}
content.addEventListener('click',e=>{
  const b=e.target.closest('button');if(!b||busy)return;
  if(b.hasAttribute('data-more-notifications')){loadServiceNotifications(true);}
  else if(b.dataset.task){location.hash='task/'+b.dataset.task;}
  else if(b.hasAttribute('data-task-back')){location.hash='tasks';}
  else if(b.dataset.taskStatus){changeTaskStatus(b.dataset.taskStatus);}
  else if(b.dataset.request){location.hash=b.dataset.request;}
  else if(b.hasAttribute('data-back')){location.hash='';}
  else if(b.dataset.filter){filter=b.dataset.filter;loadList();}
  else if(b.hasAttribute('data-retry')){refresh();}
  else if(b.id==='more'){b.disabled=true;loadList(true);}
  else if(b.dataset.status==='closed'){document.getElementById('confirm-close').hidden=false;document.getElementById('close-yes').focus();}
  else if(b.dataset.status){changeStatus(b.dataset.status);}
  else if(b.id==='close-yes'){changeStatus('closed');}
  else if(b.id==='close-no'){document.getElementById('confirm-close').hidden=true;}
});
window.addEventListener('hashchange',()=>{refresh();window.scrollTo(0,0);});
installServiceRefresh({canRefresh:()=>!busy&&main.getAttribute('aria-busy')!=='true'&&['','tasks','inbox'].includes(location.hash.slice(1))&&!document.querySelector('dialog[open]'),refresh});
document.getElementById('new-task').addEventListener('click',()=>{if(!busy){newTaskId=crypto.randomUUID();location.hash='new-task';}});
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!document.querySelector('#service-chat textarea')?.value.trim()&&!document.getElementById('work-report'))refresh();});
async function start(){
  try{
    const c=await api('config');configured=c.configured;readOnly=!!c.read_only;serviceIdentity=c.identity?{...c.identity,name:c.identity.display_name||c.identity.name}:serviceIdentity;
    serviceSource=c.source||'doorapp';serviceAgent=c.active_role||serviceAgent;
    if(serviceAgent){const u=new URL(location.href);u.searchParams.set('agent',serviceAgent);history.replaceState(null,'',u);document.querySelectorAll('.service-nav a,.service-head-actions>a').forEach(a=>{const link=new URL(a.href);link.searchParams.set('agent',serviceAgent);a.href=link.pathname+link.search+link.hash;});}
    document.body.classList.toggle('service-technician',serviceIdentity.role==='technician');
    document.querySelector('.service-head small').textContent='Сервис';
    document.getElementById('service-role-name').textContent=serviceIdentity.name;
    document.getElementById('service-role-title').textContent=serviceIdentity.role==='technician'?'Сервисник':'Руководитель сервиса';
    if(serviceIdentity.role==='technician')document.querySelectorAll('.service-head-actions>a,#new-task').forEach(el=>el.hidden=true);
    {
      try{
        const response=await fetch('/api/agents');if(!response.ok)throw Error();
        const agents=await response.json();
        document.getElementById('service-role-options').innerHTML=agents.map(a=>`<a href="${esc(a.url||'/app?agent='+encodeURIComponent(a.key))}" ${a.key===c.active_role?'aria-current="page"':''}><b>${esc((a.people||[]).join(', ')||a.title)}</b><small>${esc((a.roles||[]).join(', '))}</small></a>`).join('');
      }catch{document.getElementById('service-role-options').innerHTML='<a href="/app">Открыть выбор роли в приложении</a>';}
    }
    if(readOnly)document.querySelector('.service-head small').textContent='Сервис · только просмотр';
    refresh();
  }catch(e){message.textContent=e.message;content.innerHTML='';main.setAttribute('aria-busy','false');}
}
function openBotTaskDraft(draft){taskDraft={...draft};newTaskId=crypto.randomUUID();location.hash='new-task';}
function renderTaskForm(){
  ++generation;current=null;message.textContent='';main.setAttribute('aria-busy','false');newTaskId=newTaskId||crypto.randomUUID();
  content.innerHTML=`<button class="service-button" data-task-back>← Задачи сервиса</button><h1 style="margin-top:22px">Новая задача</h1><p class="service-sub">Самостоятельная задача сервиса</p>
  <form class="service-form" id="create-task-form"><label>Название<input name="title" required maxlength="240" autocomplete="off"></label><label>Описание<textarea name="description" maxlength="8000"></textarea></label><label>Исполнитель<input name="assignee" maxlength="200" autocomplete="off" placeholder="Имя исполнителя"></label><label>Срок<input name="due_date" type="date"></label><label>Срочность<select name="urgency"><option value="normal">Обычная</option><option value="urgent">Срочно</option></select></label><button class="service-button primary" type="submit">Создать задачу</button></form>`;
  if(taskDraft){for(const name of ['title','description','assignee','due_date','urgency']){const field=content.querySelector(`[name="${name}"]`);if(field)field.value=taskDraft[name]??'';}taskDraft=null;}
  content.querySelector('[name=title]').focus();
}
function renderTask(r){
  current=r;view='tasks';
  const fields=[['Исполнитель',r.assignee||'Не указан'],['Срок',date(r.due_date)],['Создал',r.created_by],['Создана',date(r.created_at)]];
  if(r.closed_at)fields.push(['Закрыл',r.closed_by],['Закрыта',date(r.closed_at)]);
  const actions=r.status==='closed'||r.status==='cancelled'?[['open','Открыть заново']]:[['in_progress','Взять в работу'],['closed','Закрыть задачу'],['cancelled','Отменить задачу']].filter(([s])=>s!==r.status);
  content.innerHTML=`<button class="service-button" data-task-back>← Задачи сервиса</button><div class="service-meta" style="margin:22px 0 10px">${status(r)}<span>Задача сервиса</span>${r.urgency==='urgent'?'<span class="service-urgent">Срочно</span>':''}</div><h1 style="font-size:26px">${esc(r.title)}</h1><dl class="service-fields">${fields.map(([k,v])=>`<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl>${r.description?`<div class="service-note">${esc(r.description)}</div>`:''}<div class="service-actions">${actions.map(([s,t])=>`<button class="service-button ${s==='closed'?'primary':''}" data-task-status="${s}">${t}</button>`).join('')}</div><h2 style="font-size:18px;margin:26px 0 12px">История задачи</h2><ul class="service-history">${r.history.slice().reverse().map(h=>`<li><small>${esc(h.actor)} · ${esc(date(h.at))}</small><p>${esc(h.text)}</p></li>`).join('')}</ul><section class="service-bot" id="service-chat" aria-label="Бот сервиса"></section>`;
  serviceChat.mount('tasks',r.id,api,openBotTaskDraft);
}
async function loadTask(id){
  const g=++generation;message.textContent='';main.setAttribute('aria-busy','true');content.innerHTML='<div class="service-empty">Загружаю задачу…</div>';
  try{const data=await api('tasks/'+encodeURIComponent(id));if(g===generation)renderTask(data.item);}
  catch(e){if(g===generation){message.textContent=e.message;content.innerHTML='<button class="service-button" data-task-back>← Задачи сервиса</button>';}}
  finally{if(g===generation)main.setAttribute('aria-busy','false');}
}
async function changeTaskStatus(next){
  if(busy||!current)return;busy=true;message.textContent='';content.querySelectorAll('button').forEach(b=>b.disabled=true);
  try{const data=await api('tasks/'+encodeURIComponent(current.id)+'/status',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({status:next,version:current.version})});renderTask(data.item);}
  catch(e){message.textContent=e.message;}
  finally{busy=false;content.querySelectorAll('button').forEach(b=>b.disabled=false);}
}
content.addEventListener('submit',async e=>{
  if(e.target.id!=='create-task-form')return;e.preventDefault();if(busy)return;
  const form=e.target,values=new FormData(form),body=Object.fromEntries(values);body.id=newTaskId;body.due_date=body.due_date||null;
  if(!body.title.trim()){message.textContent='Введите название задачи';return;}
  busy=true;message.textContent='';form.querySelector('button[type=submit]').disabled=true;
  try{const data=await api('tasks',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});newTaskId=null;busy=false;location.hash='task/'+data.item.id;}
  catch(err){message.textContent=err.message;}
  finally{busy=false;const b=form.querySelector('button[type=submit]');if(b)b.disabled=false;}
});
document.getElementById('service-logout').addEventListener('click',async()=>{await fetch('/api/logout',{method:'POST'});location.assign('/login');});
start();
