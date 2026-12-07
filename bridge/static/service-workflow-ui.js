window.serviceWorkflowUI = {
  names:{new:'Новая',accepted:'Принята',assigned:'Выезд назначен',working:'В работе',problem:'Проблема',completed:'На проверке',closed:'Закрыта',deferred:'Отложена',cancelled:'Отменена'},
  team:[], pending:new Map(),
  tech(){return serviceIdentity?.role==='technician';},
  phase(r){return ['closed','cancelled'].includes(r.status)?r.status:(r.service?.phase||'new');},
  when(value){return value?new Date(value).toLocaleString('ru-RU',{timeZone:'Asia/Almaty',day:'numeric',month:'long',hour:'2-digit',minute:'2-digit'}):'Время не назначено';},
  time(value){return value?new Date(value).toLocaleTimeString('ru-RU',{timeZone:'Asia/Almaty',hour:'2-digit',minute:'2-digit'}):'—';},
  visitDay(value){return value?new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Almaty',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(value)):'';},
  meta(r){const v=r.service;return v?.assignee_name?`<span class="service-card-place">${esc(v.assignee_name)} · ${esc(this.when(v.visit_at))}</span>`:'';},
  async loadTeam(){try{this.team=(await api('team')).items;const host=document.getElementById('visit-assignee');if(host){host.innerHTML='<option value="">Выберите исполнителя</option>'+this.team.map(p=>`<option value="${esc(p.id)}">${esc(p.full_name)} · ${p.today_visits||0} выездов сегодня</option>`).join('');if(current?.service?.assignee_id)host.value=current.service.assignee_id;}}catch(e){const error=document.getElementById('workflow-error');if(error)error.textContent=e.message;}},
  leadPanel(r,data){
    const v=r.service||{phase:'new',version:0},phase=this.phase(r);
    const info=v.assignee_name?serviceRequestUI.section('Назначенный выезд',[['Исполнитель',v.assignee_name],['Когда',this.when(v.visit_at)],['Работа',v.work_plan],['Инструмент',v.tools||'Не указан'],['Второй человек',v.helper?'Нужен':'Не нужен'],['Дефект',v.defect],['Принял',v.accepted_by],['Проблема',v.problem]]):'';
    const chronology=this.history(data);
    if(readOnly)return info+chronology;
    if(phase==='new')return `<section class="service-panel workflow-assistant"><p>Новая заявка из DoorApp. Примите её и назначьте сервисника.</p><div class="service-actions"><button class="service-button primary" data-visit-action="accept">Принять заявку</button></div><p id="workflow-error" role="alert"></p></section>`+chronology;
    if(phase==='closed')return info+`<section class="service-panel"><h2>Работа завершена</h2><p>Отчёт, фото и видео сохранены в заявке.</p><div class="service-actions"><button class="service-button" data-return-form>Вернуть в работу</button></div>${this.reasonForm('return')}</section>`+chronology;
    if(phase==='completed')return info+`<section class="service-panel workflow-assistant"><h2>Проверить выполненную работу</h2><p>Сервисник отправил отчёт. Посмотрите результат и фото/видео ниже.</p><div class="service-actions"><button class="service-button primary" data-visit-action="close">Отчёт принят · закрыть</button><button class="service-button" data-return-form>Вернуть на доработку</button></div>${this.reasonForm('return')}<p id="workflow-error" role="alert"></p></section>`+chronology;
    return info+`<section class="service-panel workflow-assistant"><h2>${v.assignee_id?'Изменить назначение':'Назначить исполнителя'}</h2><p>Укажите дефект, сервисника и время выезда.</p><form class="service-form" id="visit-form"><label>Вид дефекта<input name="defect" maxlength="240" value="${esc(v.defect||r.work_type||'')}"></label><label>Сервисник<select id="visit-assignee" name="assignee_id" required><option value="">Загружаю исполнителей…</option></select></label><label>Дата и время выезда (Казахстан, UTC+5)<input type="datetime-local" name="visit_at" required value="${esc(v.visit_at?this.localInput(v.visit_at):'')}"></label><label>Что сделать<textarea name="work_plan" required maxlength="2000">${esc(v.work_plan||r.work_detail||r.problem||'')}</textarea></label><label>Инструмент<input name="tools" maxlength="500" value="${esc(v.tools||'')}"></label><label class="workflow-checkbox"><input type="checkbox" name="helper" ${v.helper?'checked':''}>Нужен второй человек</label><button class="service-button primary" type="submit">${v.assignee_id?'Сохранить назначение':'Назначить выезд'}</button></form><p class="service-report-state" id="workflow-error" role="alert"></p></section>`+chronology;
  },
  localInput(value){const parts=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Almaty',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(value));return parts.replace(' ','T');},
  reasonForm(action){return `<form class="service-form" id="visit-reason-form" data-action="${action}" hidden><label>${action==='return'?'Причина возврата':'Что произошло?'}<textarea name="reason" required maxlength="2000"></textarea></label><button class="service-button primary" type="submit">${action==='return'?'Вернуть в работу':'Сообщить руководителю'}</button></form>`;},
  history(data){const events=data.workflow_history||[];return events.length?`<section class="service-panel"><h2>Ход выезда</h2><ul class="service-history">${events.map(e=>`<li><small>${esc(this.when(e.at))}</small><p>${esc(e.body)}</p>${!e.synced?'<small>История сохранена в Entryx, ожидает синхронизации с DoorApp</small>':''}</li>`).join('')}</ul></section>`:'';},
  renderToday(){
    const today=serviceRequestUI.today(),groups=[];
    const pending=items.filter(r=>!['completed','closed','cancelled'].includes(this.phase(r)));
    const current=pending.filter(r=>this.visitDay(r.service?.visit_at)<=today);
    const future=pending.filter(r=>this.visitDay(r.service?.visit_at)>today);
    const review=items.filter(r=>this.phase(r)==='completed');
    const closed=items.filter(r=>['closed','cancelled'].includes(this.phase(r)));
    for(const [label,rows] of [['Сегодня и незавершённые выезды',current],['Следующие выезды',future],['Отправлены на проверку',review],['Завершённые',closed]])if(rows.length)groups.push([label,rows]);
    content.innerHTML=`<div class="service-eyebrow">${esc(new Date().toLocaleDateString('ru-RU',{weekday:'long',day:'numeric',month:'long'}))} · ${esc(serviceIdentity.name)}</div><h1>Сегодня</h1><p class="service-sub">Только назначенные вам заявки</p><div class="service-filters" aria-label="Мои выезды">${Object.entries({active:'Мои выезды',closed:'Завершённые',all:'Все мои заявки'}).map(([key,text])=>`<button data-filter="${key}" aria-pressed="${filter===key}">${text}</button>`).join('')}</div>${groups.map(([label,rows])=>`<div class="service-section-title"><h2>${label}</h2><span>${rows.length}</span></div><div class="service-list">${rows.map(r=>`<button class="service-card workflow-visit" data-request="${esc(r.id)}"><span class="workflow-time">${esc(this.time(r.service?.visit_at))}</span><span class="service-meta">${status(r)}</span><h3>${esc([r.complex?.name,r.apartment?.number?'кв. '+r.apartment.number:''].filter(Boolean).join(' · ')||'Сервисная заявка')}</h3><span>${esc(r.service?.defect||r.problem||title(r))}</span><span class="service-card-place">${esc(this.when(r.service?.visit_at))}</span></button>`).join('')}</div>`).join('')||'<div class="service-empty"><b>Выездов пока нет</b>Назначенные руководителем заявки появятся здесь.</div>'}${hasMore?'<button id="more" class="service-button">Показать ещё</button>':''}`;
  },
  renderTech(data){
    const r=data.item,v=r.service;current=r;serviceRequestUI.media=data.media||[];
    const phase=this.phase(r),editable=!readOnly&&['assigned','working','problem'].includes(phase);
    content.innerHTML=`<button class="service-button service-back" data-back>← Мои выезды</button><header class="service-detail-head"><div class="service-meta">${status(r)}${serviceRequestUI.typeTag(r)}</div><div class="service-detail-place">${esc(place(r))}</div><h1>${esc(v.defect||r.problem||title(r))}</h1><p class="service-sub">Выезд ${esc(this.when(v.visit_at))}</p></header><div class="workflow-dialog"><div class="workflow-bubble"><small>Ассистент сервиса</small><p>${phase==='completed'?'Отчёт передан руководителю. После проверки здесь появится результат.':phase==='closed'?'Работа принята руководителем. Заявка закрыта.':'Заявка назначена на вас. Данные для выезда — ниже.'}</p></div>${serviceRequestUI.section('Ваш выезд',[['Адрес',place(r)],['Клиент',r.resident_name],['Контакт',r.resident_contact],['Что сделать',v.work_plan],['Инструмент',v.tools||'Не указан'],['Доп. специалист',v.helper?'Нужен второй человек':'Не нужен'],['Руководитель',v.assigned_by],['Причина возврата',v.return_reason],['Проблема',v.problem]])}${r.resident_contact?`<a class="service-button" href="tel:${esc(r.resident_contact.replace(/[^+\d]/g,''))}">Позвонить клиенту</a>`:''}${this.meta(r)}${this.history(data)}<section class="service-panel"><h2>Фото и видео по заявке</h2>${data.media?.length?serviceRequestUI.mediaTiles(data.media):'<p class="service-sub">Вложений пока нет</p>'}</section>${editable?`<div class="workflow-bubble"><small>Ассистент сервиса</small><p>Когда закончите — нажмите «Выполнено», приложите фото или видео и опишите результат. Если возникла проблема — сообщите руководителю.</p></div><div class="service-actions">${phase==='assigned'?'<button class="service-button" data-visit-action="start">Начать работу</button>':''}<button class="service-button primary" data-open-report>Выполнено</button><button class="service-button" data-problem-form>Проблема</button></div>${this.reasonForm('problem')}${serviceRequestUI.reportForm(r)}`:''}${this.reportMessages(data)}</div><p class="service-report-state" id="workflow-error" role="alert"></p>`;
    serviceRequestUI.restoreDraft();
  },
  reportMessages(data){const reports=(data.history||[]).filter(e=>e.event_key?.startsWith('entryx-report:')||e.body?.startsWith('Фото/видеоотчёт'));return reports.map(e=>`<div class="workflow-bubble user"><small>Отчёт · ${esc(e.actor_name||'Исполнитель')} · ${esc(this.when(e.created_at))}</small><p>${esc(e.body)}</p></div>`).join('');},
  async command(action,values={}){
    if(busy||!current)return;
    const id=current.id,payload={action,version:current.service?.version||0,...values};
    const key=id+JSON.stringify(payload);if(!this.pending.has(key))this.pending.set(key,crypto.randomUUID());payload.id=this.pending.get(key);
    const buttons=[...content.querySelectorAll('button:not(:disabled)')];busy=true;buttons.forEach(el=>el.disabled=true);
    try{const result=await api('requests/'+id+'/workflow',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});this.pending.delete(key);await loadDetail(id);if(!result.history_synced)message.textContent='Действие сохранено. История DoorApp синхронизируется при повторном открытии.';}
    catch(e){const error=document.getElementById('workflow-error');if(error)error.textContent=e.message;else message.textContent=e.message;}
    finally{busy=false;buttons.forEach(el=>{if(el.isConnected)el.disabled=false;});}
  }
};
document.addEventListener('click',event=>{
  const button=event.target.closest('button');if(!button||busy)return;
  if(button.dataset.visitAction)serviceWorkflowUI.command(button.dataset.visitAction);
  if(button.hasAttribute('data-return-form')||button.hasAttribute('data-problem-form')){const form=document.getElementById('visit-reason-form');if(form){form.hidden=false;form.querySelector('textarea').focus();}}
});
document.addEventListener('submit',event=>{
  if(event.target.id==='visit-form'){
    event.preventDefault();const values=Object.fromEntries(new FormData(event.target));values.visit_at=values.visit_at+'+05:00';values.helper=event.target.elements.helper.checked;serviceWorkflowUI.command('assign',values);
  }
  if(event.target.id==='visit-reason-form'){event.preventDefault();serviceWorkflowUI.command(event.target.dataset.action,{reason:event.target.elements.reason.value});}
});
