
let activeRole=new URLSearchParams(location.search).get('agent');
if(activeRole)document.querySelectorAll('a[href^="/service"]').forEach(a=>{const u=new URL(a.href);u.searchParams.set('agent',activeRole);a.href=u.pathname+u.search+u.hash;});
const $=s=>document.querySelector(s),esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));let objects=[],requests=[],localSource=false,uploadObject=null;
const msg=t=>$('#message').textContent=t||'';
function serviceURL(path){const u=new URL(path,location.origin);if(activeRole)u.searchParams.set('agent',activeRole);return u.pathname+u.search+u.hash;}
async function api(path,body){const r=await fetch(serviceURL('/api/service/business/'+path),{...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})}),d=await r.json();if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:'Проверьте заполненные поля');return d;}

function values(form){return Object.fromEntries(new FormData(form))}function setForm(form,row){form.reset();for(const el of form.elements)if(el.name&&row[el.name]!=null)el.value=['doors','locks'].includes(el.name)?row[el.name].map(x=>[x.model,...(el.name==='doors'?[x.type]:[]),x.quantity].join(' | ')).join('\n'):row[el.name]}
const warranty={active:'Действует',expired:'Истекла',future:'Ещё не началась',unknown:'Нет условий'};const statuses={open:'Новая',in_progress:'В работе',closed:'Закрыта',deferred:'Отложена',cancelled:'Отменена'};
async function loadObjects(){const deals=await api('core-deals');const select=$('#core-deal'),previous=select.value;select.innerHTML='<option value="">Не связана</option>'+deals.items.map(d=>`<option value="${d.id}">${esc(d.name)}</option>`).join('');select.value=previous;const d=await api('objects');objects=d.items;localSource=d.local_source;$('#alerts').innerHTML=d.alerts.map(a=>`<div class="alert">${esc(a.text)} ${esc(a.owner||'')}</div>`).join('');document.querySelectorAll('.object-select').forEach(s=>{const v=s.value,all=s.closest('#filters');s.innerHTML=`<option value="">${all?'Все':'Выберите ЖК'}</option>`+objects.map(o=>`<option value="${o.id}">${esc(o.name)}</option>`).join('');s.value=v});$('#source-note').textContent=localSource?'Заявка будет создана в EntryX. Сообщения из внешних каналов здесь регистрирует сотрудник.':d.source==='entryx'?'Заявки хранятся в собственной базе EntryX.':'Заявки DoorApp создаются в исходной системе; подключение автоматического приёма отложено.';$('#intake-form').hidden=!localSource;
$('#object-list').innerHTML=`<table><tr><th>ЖК / договор</th><th>Гарантия</th><th>SLA</th><th>Документы</th><th></th></tr>${objects.map(o=>`<tr><td><b>${esc(o.name)}</b><br>${esc(o.contract_number)}<br><small>${esc(o.address)}</small></td><td>${warranty[o.warranty_status]}<br>${esc(o.warranty_start||'—')} → ${esc(o.warranty_end||'—')}<br><small>${esc(o.warranty_terms)}</small></td><td>${o.sla_days?esc(o.sla_days)+' '+(o.sla_calendar==='business'?'рабочих':'календарных')+' дн.':'Не задан'}<br><small>${o.sla_basis==='accepted'?'От принятия':'От поступления'}</small></td><td>${o.documents.map(f=>`<a href="/api/service/business/documents/${f.id}">${esc(f.name)}</a><br>`).join('')}<button data-document="${o.id}">Прикрепить договор</button></td><td><button data-object="${o.id}">Изменить</button><button data-history="${o.id}">История</button></td></tr>`).join('')}</table>`;
$('#retention-list').innerHTML=`<table><tr><th>ЖК</th><th>Удержано</th><th>Возвращено</th><th>Остаток</th><th>Срок / ответственный</th></tr>${objects.filter(o=>Number(o.retention_amount)>0).map(o=>`<tr><td>${esc(o.name)}</td><td>${esc(o.retention_amount)} ${o.currency}</td><td>${esc(o.retention_received)}</td><td>${esc(o.retention_remaining)}${o.retention_overdue?' · просрочено':''}</td><td>${esc(o.retention_due)}<br>${esc(o.retention_owner)}<br><small>${esc(o.retention_conditions)}</small></td></tr>`).join('')}</table>`}
let visibleRequests=6,reportSequence=0;
const monthInput=$('#report-month');
const monthKey=d=>`${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}`;
const todayKey=monthKey(new Date());monthInput.max=todayKey;monthInput.value=todayKey;
function setMonthRange(){
 const [year,month]=monthInput.value.split('-').map(Number);
 if(!year||!month||month<1||month>12)return false;
 $('#filters [name=start]').value=`${year}-${String(month).padStart(2,'0')}-01`;
 $('#filters [name=end]').value=`${year}-${String(month).padStart(2,'0')}-${new Date(year,month,0).getDate()}`;
 $('#month-next').disabled=monthInput.value>=todayKey;return true;
}
setMonthRange();
function periodLabel(){
 const form=values($('#filters')),[year,month]=monthInput.value.split('-').map(Number);
 if(year&&month&&form.start===`${monthInput.value}-01`&&form.end===`${monthInput.value}-${new Date(year,month,0).getDate()}`){
  const label=new Intl.DateTimeFormat('ru-RU',{month:'long',year:'numeric'}).format(new Date(year,month-1,15));return label.charAt(0).toUpperCase()+label.slice(1);
 }
 const format=value=>value?value.split('-').reverse().join('.'):'';
 return form.start||form.end?`${format(form.start)||'Начало'} — ${format(form.end)||'сегодня'}`:'Все заявки';
}
function breakdown(title,group,total,note,{limit=7,kind=''}={}){
 const rows=Object.entries(group||{}).sort((a,b)=>b[1].total-a[1].total||a[0].localeCompare(b[0],'ru'));
 const known=rows.filter(([name])=>name!=='Не указано'),unknown=rows.find(([name])=>name==='Не указано');
 const shown=[...known.slice(0,limit),...(unknown?[unknown]:[])];
 let content=shown.map(([name,counts])=>{
  const label=name==='Не указано'?(kind==='objects'?'ЖК не указан':'Не указан'):name;
  return `<div class="business-bar-row ${name==='Не указано'?'is-unknown':''}"><div class="business-bar-label"><span>${esc(label)}</span><b>${Number(counts.total)}</b></div><div class="business-bar-track" aria-hidden="true"><span style="width:${total?Math.max(0,Math.min(100,Number(counts.total)/total*100)):0}%"></span></div></div>`;
 }).join('');
 if(!known.length&&kind==='defects')content=`<p class="business-unknown">Вид дефекта не заполнен в ${total} ${total===1?'заявке':'заявках'}. Он появится здесь после заполнения карточек.</p>`;
 const remaining=known.slice(limit).reduce((sum,[,c])=>sum+Number(c.total),0);
 return `<section class="business-panel ${kind==='objects'?'is-wide':''}"><h2>${esc(title)}</h2><p>${esc(note)}</p><div class="business-breakdown">${content}</div>${remaining?`<div class="business-panel-note">Другие категории: ${remaining} заявок</div>`:''}${kind==='defects'?'<div id="factory-defect-fact" class="business-defect-fact"></div>':''}</section>`;
}
function renderRequests(){
 $('#request-count').textContent=String(requests.length);
 $('#request-list').innerHTML=requests.slice(0,visibleRequests).map(r=>`<article class="business-request"><div class="business-request-copy"><a href="${esc(serviceURL('/service#'+r.id))}">${esc(r.object_name||r.address||'ЖК не указан')}</a><p>${esc(r.problem||r.work_detail||'Описание не заполнено')}</p><div class="business-request-meta"><span class="business-status ${r.status==='closed'?'is-closed':''}">${statuses[r.status]||esc(r.status)}</span>${r.contract.overdue?'<span class="business-status is-overdue">Просрочена</span>':''}${esc(r.work_type||'Вид работ не указан')}${r.worker_name?' · '+esc(r.worker_name):''}${r.received_date?' · '+esc(r.received_date.split('-').reverse().join('.')):''}</div></div><button data-terms="${esc(r.id)}" type="button">Условия</button></article>`).join('');
 $('#requests-more').hidden=visibleRequests>=requests.length;
}
$('#requests-more').onclick=()=>{visibleRequests+=6;renderRequests();};
async function analytics(){
 const sequence=++reportSequence;$('#business-main').setAttribute('aria-busy','true');
 try{
  const q=new URLSearchParams([...new FormData($('#filters'))].filter(([,v])=>v));
  const d=await api('analytics?'+q);if(sequence!==reportSequence)return;
  $('#export').href=serviceURL('/api/service/business/analytics?'+q+'&export=true');
  requests=d.items;visibleRequests=6;const t=d.totals;
  $('#period-label').textContent=periodLabel();
  const metrics=[['total','Поступило заявок'],['warranty','Гарантийные'],['paid','Платные'],['closed','Закрыто из них']];
  $('#metrics').innerHTML=metrics.map(([key,label])=>`<div class="business-metric ${key==='total'?'is-total':''}"><b>${Number(t[key]||0)}</b><span>${label}</span></div>`).join('');
  const noDue=requests.filter(r=>!r.contract.due_date).length,cancelled=requests.filter(r=>r.status==='cancelled').length;
  $('#period-summary').innerHTML=`<span>Активных <b>${Number(t.active)}</b></span>${t.overdue?`<span>Просрочено <b>${Number(t.overdue)}</b></span>`:''}${noDue?`<span>Без срока <b>${noDue}</b></span>`:''}${cancelled?`<span>Отменено <b>${cancelled}</b></span>`:''}${t.type_unknown?`<span>Тип не указан <b>${Number(t.type_unknown)}</b></span>`:''}`;
  $('#analytics-empty').hidden=t.total>0;$('#dashboard-groups').hidden=!t.total;
  $('#dashboard-groups').innerHTML=breakdown('Виды работ',d.groups.work_type,t.total,'Какую работу указали в заявке')+breakdown('Виды дефектов',d.groups.defect_name,t.total,'По заполненным карточкам',{kind:'defects'})+breakdown('Заявки по ЖК',d.groups.object_name,t.total,'Объекты, по которым поступили обращения',{kind:'objects',limit:8});
  $('#factory-defect-fact').innerHTML=`<span>Отметка «Заводской брак»</span><b>${Number(t.factory_defect||0)}</b>`;
  renderRequests();
  const dims={factory_name:'По заводам',worker_name:'По исполнителям',brigade_name:'По бригадам'};
  $('#groups').innerHTML=Object.entries(dims).map(([key,title])=>breakdown(title,d.groups[key],t.total,'За выбранный период')).join('');
  msg('');
 }finally{if(sequence===reportSequence)$('#business-main').setAttribute('aria-busy','false');}
}
monthInput.onchange=()=>{if(setMonthRange())analytics().catch(e=>msg(e.message));};
for(const [id,delta] of [['month-prev',-1],['month-next',1]])$("#"+id).onclick=()=>{const [year,month]=monthInput.value.split('-').map(Number);monthInput.value=monthKey(new Date(year,month-1+delta,15));if(setMonthRange())analytics().catch(e=>msg(e.message));};
async function loadIdentity(){
 const response=await fetch(serviceURL('/api/service/config'));if(!response.ok)throw Error('Не удалось проверить доступ к сервису');const config=await response.json();activeRole=config.active_role||activeRole;
 document.querySelectorAll('a[href^="/service"]').forEach(a=>{a.href=serviceURL(a.getAttribute('href'));});
 window.dispatchEvent(new CustomEvent('entryx:header-update',{detail:{agent:activeRole,name:config.identity.display_name||config.identity.name}}));
}
$('#new-object').onclick=()=>{setForm($('#object-form'),{version:0,retention_amount:'0'});$('#object-dialog').showModal()};document.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b)return;if(b.dataset.close)$('#'+b.dataset.close).close();if(b.dataset.object){setForm($('#object-form'),objects.find(o=>o.id===b.dataset.object));$('#object-dialog').showModal()}if(b.dataset.terms){const r=requests.find(r=>r.id===b.dataset.terms);setForm($('#terms-form'),{...r.contract,id:r.id,reason:r.contract.billing_reason||''});$('#terms-dialog').showModal()}if(b.dataset.document){uploadObject=b.dataset.document;$('#document-file').click()}if(b.dataset.history)try{const d=await api('history/'+b.dataset.history);msg(d.items.map(h=>h.at+' · '+h.actor+'\n'+h.body).join('\n\n'))}catch(e){msg(e.message)}});
$('#object-form').onsubmit=async e=>{e.preventDefault();const data=values(e.target);data.version=Number(data.version);if(!data.id)delete data.id;for(const k of ['handover_date','warranty_start','warranty_end','retention_due','sla_days','core_deal_id'])data[k]=data[k]||null;try{
 for(const k of ['doors','locks']){
  data[k]=data[k].split('\n').filter(s=>s.trim()).map(s=>{
   const parts=s.split('|').map(x=>x.trim()),quantity=Number(parts.pop());
   if(!parts[0]||parts.length!==(k==='doors'?2:1)||!Number.isInteger(quantity)||quantity<=0)throw Error('Проверьте модель, разделители | и количество');
   return {model:parts[0],type:parts[1]||'',quantity}
  })
 }
 await api('objects',data);$('#object-dialog').close();await loadObjects();await analytics();msg('Условия сохранены. Ранее рассчитанные сроки заявок сохранены.')}catch(e){msg(e.message)}};
$('#intake-form').onsubmit=async e=>{e.preventDefault();const f=e.target;f.dataset.id||=crypto.randomUUID();try{const d=await api('intake',{...values(f),id:f.dataset.id});delete f.dataset.id;f.reset();await analytics();msg('Заявка зарегистрирована. Назначьте выезд в карточке: '+d.item.id)}catch(e){msg(e.message)}};
$('#receipt-form').onsubmit=async e=>{e.preventDefault();const f=e.target,v=values(f);f.dataset.id||=crypto.randomUUID();try{await api('objects/'+v.object_id+'/receipts',{id:f.dataset.id,amount:v.amount,paid_at:v.paid_at,reference:v.reference});delete f.dataset.id;f.reset();await loadObjects();msg('Возврат записан. Остаток обновлён.')}catch(e){msg(e.message)}};
$('#terms-form').onsubmit=async e=>{e.preventDefault();const v=values(e.target);try{await api('requests/'+v.id,{version:Number(v.version),object_id:v.object_id||null,defect:v.defect,billing:v.billing,reason:v.reason,due_date:v.due_date||null});$('#terms-dialog').close();await analytics();msg('Решение и история изменения сохранены.')}catch(e){msg(e.message)}};
$('#document-file').onchange=async e=>{const file=e.target.files[0];if(!file||!uploadObject)return;const body=new FormData();body.append('file',file);try{const r=await fetch(serviceURL('/api/service/business/objects/'+uploadObject+'/documents'),{method:'POST',body}),d=await r.json();if(!r.ok)throw Error(d.detail);await loadObjects();msg('Документ сохранён')}catch(e){msg(e.message)}finally{e.target.value=''}};$('#filters').onsubmit=e=>{e.preventDefault();analytics().catch(e=>msg(e.message))};loadIdentity().then(()=>Promise.all([loadObjects(),analytics()])).catch(e=>{msg(e.message);$('#business-main').setAttribute('aria-busy','false');});
