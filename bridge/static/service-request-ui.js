/* DoorApp presentation and work reports. Source records remain in Supabase. */
window.serviceRequestUI = {
  media: [], drafts: new Map(), summary: null, viewer: null,
  today() { return new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Almaty',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date()); },
  typeTag(r) { return r.type==='warranty'?'<span class="service-tag warranty">Гарантийная</span>':r.type==='paid'?'<span class="service-tag paid">Платная</span>':''; },
  card(r) {
    const location=[r.complex?.name,r.apartment?.number?'кв. '+r.apartment.number:''].filter(Boolean).join(' · ')||r.city||'Сервисная заявка';
    return `<button class="service-card" data-request="${esc(r.id)}"><span class="service-card-place">${esc(location)}</span><h3>${esc(r.problem||title(r))}</h3>${r.address?`<span class="service-card-place">${esc(r.address)}</span>`:''}<span class="service-meta">${status(r)}${this.typeTag(r)}${r.urgency==='urgent'?'<span class="service-urgent">Срочно</span>':''}</span>${serviceWorkflowUI.meta(r)}<span class="service-card-bottom"><span class="service-card-date">${r.service?.visit_at?'Выезд: '+esc(serviceWorkflowUI.when(r.service.visit_at)):r.planned_date?'Запланировано: '+esc(date(r.planned_date)):'Дата не назначена'}</span><span class="service-card-open">Открыть →</span></span></button>`;
  },
  renderList() {
    if(serviceWorkflowUI.tech()){serviceWorkflowUI.renderToday();return;}
    const groups=[];let remaining=items;
    if(filter==='active') {
      const fresh=items.filter(r=>serviceWorkflowUI.phase(r)==='new');
      const review=items.filter(r=>serviceWorkflowUI.phase(r)==='completed');
      const today=items.filter(r=>!fresh.includes(r)&&!review.includes(r)&&serviceWorkflowUI.visitDay(r.service?.visit_at)===this.today());
      remaining=items.filter(r=>!fresh.includes(r)&&!today.includes(r)&&!review.includes(r));
      if(fresh.length)groups.push(['Новые заявки',fresh]);
      if(review.length)groups.push(['Ожидают проверки отчёта',review]);
      if(today.length)groups.push(['Запланировано на сегодня',today]);
    }
    if(remaining.length)groups.push([filter==='active'?'Остальные активные заявки':(labels[filter]||'Заявки'),remaining]);
    content.innerHTML=`<div class="service-eyebrow">${esc(new Date().toLocaleDateString('ru-RU',{weekday:'long',day:'numeric',month:'long'}))}</div><h1>Сервис</h1><div class="service-stats" aria-label="Показатели сервиса">${[['active','активных'],['new','новых'],['closed_week','закрыто за 7 дней']].map(([k,l])=>`<div class="service-stat ${k==='new'?'accent':''}"><b data-stat="${k}">${this.summary?esc(this.summary[k]):'—'}</b><span>${l}</span></div>`).join('')}</div>${switchHTML()}<div class="service-filters" aria-label="Статус заявок">${Object.entries({active:'Активные','phase:new':'Новые','phase:accepted':'Принятые','phase:assigned':'Назначенные','phase:working':'В работе','phase:problem':'Проблемы','phase:completed':'На проверке',closed:'Закрытые',all:'Все'}).map(([k,v])=>`<button data-filter="${k}" aria-pressed="${filter===k}">${v}</button>`).join('')}</div>${groups.map(([label,rows])=>`<div class="service-section-title"><h2>${label}</h2><span>${rows.length}${hasMore?' на странице':''}</span></div><div class="service-list">${rows.map(r=>this.card(r)).join('')}</div>`).join('')||'<div class="service-empty"><b>Заявок пока нет</b>С выбранным статусом ничего не найдено.</div>'}${hasMore?'<button class="service-button" id="more" style="margin-top:20px">Показать ещё</button>':''}<p class="service-sub" id="stats-note">Показатели по всем заявкам DoorApp, независимо от фильтра списка.</p>`;
    const g=generation;
    api('summary').then(data=>{this.summary=data;if(g!==generation)return;content.querySelectorAll('[data-stat]').forEach(el=>el.textContent=data[el.dataset.stat]);}).catch(()=>{if(g===generation&&document.getElementById('stats-note'))document.getElementById('stats-note').textContent='Показатели сейчас недоступны. Список заявок доступен.';});
  },
  section(name, rows) {
    const populated=rows.filter(([,v])=>v!==null&&v!==undefined&&v!=='');
    return populated.length?`<section class="service-panel"><h2>${esc(name)}</h2><dl class="service-fields">${populated.map(([k,v])=>`<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl></section>`:'';
  },
  mediaTiles(records, selectable=false, selected=[]) {
    return `<div class="service-media-grid">${records.map(m=>`<div class="service-media-tile"><button type="button" data-view-media="${esc(m.id)}" aria-label="Открыть ${m.kind==='video'?'видео':'фото'}">${m.kind==='video'?'<span class="service-video-thumb">▶</span>':m.mime_type==='image/heic'?'<span class="service-video-thumb">Фото HEIC</span>':`<img src="${esc(m.url)}" loading="lazy" alt="Фото ${m.stage==='after'?'после выполнения':'по заявке'}">`}<span class="media-label">${m.kind==='video'?'Видео':'Фото'} · ${m.stage==='after'?'После':'До'}${m.size_bytes?' · '+(m.size_bytes/1024/1024).toFixed(1)+' МБ':''}</span></button>${selectable?`<label class="service-media-check"><input type="checkbox" name="evidence" value="${esc(m.id)}" ${selected.includes(m.id)?'checked':''}>Включить в отчёт</label>`:''}</div>`).join('')}</div>`;
  },
  renderDetail(data) {
    if(serviceWorkflowUI.tech()){serviceWorkflowUI.renderTech(data);return;}
    const r=data.item;current=r;this.media=data.media||[];
    const actions=[];
    const money=v=>v==null?'':new Intl.NumberFormat('ru-RU').format(Number(v))+' ₸';
    content.innerHTML=`<button class="service-button service-back" data-back>← Все заявки</button><header class="service-detail-head"><div class="service-meta">${status(r)}${this.typeTag(r)}${r.urgency==='urgent'?'<span class="service-urgent">Срочно</span>':''}</div><div class="service-detail-place">${esc(place(r)||'Адрес не указан')}</div><h1>${esc(r.problem||title(r))}</h1><div class="service-meta">${esc(r.work_type||'Сервисная заявка')} · ${r.service?.visit_at?'Выезд: '+esc(serviceWorkflowUI.when(r.service.visit_at)):r.planned_date?'Запланировано: '+esc(date(r.planned_date)):'Дата не назначена'}</div><div class="service-actions">${actions.map(([s,t])=>`<button class="service-button ${s==='report'?'primary':''}" ${s==='report'?'data-open-report':`data-status="${s}"`}>${t}</button>`).join('')}</div>${readOnly?'<p class="service-sub">Заявка доступна только для просмотра.</p>':''}</header>${serviceWorkflowUI.leadPanel(r,data)}<div class="service-detail-layout"><div>${this.section('Что нужно сделать',[['Описание',r.problem],['Работы',r.work_detail],['Примечание',r.note]])}${this.section('Заявка и выезд',[['Объект',place(r)],['Плановая дата',r.service?.visit_at?serviceWorkflowUI.when(r.service.visit_at):r.planned_date?date(r.planned_date):'Не назначена'],['Планировал',r.planned_by],['Клиент',r.resident_name],['Контакт',r.resident_contact]])}${r.resident_contact?`<div class="service-actions"><a class="service-button" href="tel:${esc(r.resident_contact.replace(/[^+\d]/g,''))}">Позвонить клиенту</a></div>`:''}<section class="service-panel"><h2>Фото и видео</h2>${this.media.length?this.mediaTiles(this.media):'<p class="service-sub">Фото и видео пока не приложены.</p>'}</section>${this.reportForm(r)}${this.section('Изделие',[['Продукт',r.product],['Тип двери',r.door_type],['Модель замка',r.lock_model],['Замена',r.is_replacement==null?'':r.is_replacement?'Да':'Нет'],['Заводской брак',r.is_factory_defect==null?'':r.is_factory_defect?'Да':'Нет']])}${this.section('Оплата',[['Статус',({unpaid:'Не оплачено',partial:'Частично оплачено',paid:'Оплачено'})[r.payment_status]||r.payment_status],['Стоимость',money(r.price)],['Оплачено',money(r.amount_paid)],['Комментарий',r.payment_note]])}</div><aside><section class="service-panel"><h2>История заявки</h2><ul class="service-history">${data.history.length?data.history.map(h=>`<li><small>${esc(h.actor_name||'Система')} · ${esc(date(h.created_at))}</small><p>${esc(h.body)}</p>${h.media_paths?.length?`<small>Вложений: ${h.media_paths.length}</small>`:''}</li>`).join(''):'<li><p>Записей пока нет</p></li>'}</ul></section>${this.section('Даты и закрытие',[['Поступила',r.received_at?date(r.received_at):''],['Создана',date(r.created_at)],['Обновлена',date(r.updated_at)],['Закрыта',r.closed_at?date(r.closed_at):''],['Закрыл',r.closed_by]])}${this.section('Этапы поставки',[['Цена завода',r.stage_quoted_at?date(r.stage_quoted_at):''],['Согласовано',r.stage_approved_at?date(r.stage_approved_at):''],['Производство',r.stage_production_at?date(r.stage_production_at):''],['Доставлено',r.stage_delivered_at?date(r.stage_delivered_at):'']])}</aside></div><section class="service-bot" id="service-chat" aria-label="Бот сервиса"></section>`;
    serviceChat.mount('requests',r.id,api,openBotTaskDraft);
    this.restoreDraft();
    if(document.getElementById('visit-form'))serviceWorkflowUI.loadTeam();
  },
  draft() { if(!this.drafts.has(current.id))this.drafts.set(current.id,{id:crypto.randomUUID(),comment:'',cause:'unknown',media_ids:[]});return this.drafts.get(current.id); },
  reportForm(r) {
    if(readOnly||['closed','cancelled'].includes(r.status))return '';
    return `<section class="service-panel service-report" id="work-report" hidden><h2>Фото/видеоотчёт</h2><p class="service-report-hint">Приложите результат работы. Файлы сохраняются в исходной заявке DoorApp. До 8 файлов в отчёте, каждый до 25 МБ.</p><form id="work-report-form" class="service-form"><div class="service-actions"><button class="service-button primary" type="button" data-pick="report-photo">Снять фото</button><button class="service-button" type="button" data-pick="report-video">Видео</button><button class="service-button" type="button" data-pick="report-gallery">Из галереи</button></div><input id="report-photo" type="file" accept="image/*" capture="environment" hidden><input id="report-video" type="file" accept="video/*" capture="environment" hidden><input id="report-gallery" type="file" accept="image/*,video/*" multiple hidden><div id="report-evidence"></div><div class="service-report-state" id="report-state" role="status" aria-live="polite"></div><label>Что выполнено<textarea name="comment" required maxlength="4000" placeholder="Опишите работу и результат"></textarea></label><label>Причина<select name="cause"><option value="unknown">Не определена</option><option value="installation">Монтаж</option><option value="factory">Завод</option><option value="resident">Жилец</option></select></label><div class="service-actions">${r.service?.assignee_id?'<button class="service-button primary" type="submit" name="action" value="send">Отправить на проверку</button>':'<button class="service-button" type="submit" name="action" value="save">Сохранить отчёт</button><button class="service-button primary" type="submit" name="action" value="close">Сохранить и закрыть</button>'}</div></form></section>`;
  },
  restoreDraft() {
    const form=document.getElementById('work-report-form');if(!form)return;
    const d=this.draft();form.elements.comment.value=d.comment;form.elements.cause.value=d.cause;
    this.evidence();
  },
  evidence() { const host=document.getElementById('report-evidence');if(host)host.innerHTML=this.mediaTiles(this.media.filter(m=>m.stage==='after'),true,this.draft().media_ids); },
  openReport() { const el=document.getElementById('work-report');if(!el)return;el.hidden=false;el.scrollIntoView({behavior:'smooth',block:'start'}); },
  reportState(text,error=false) {const el=document.getElementById('report-state');if(el){el.textContent=text;el.classList.toggle('error',error);}},
  async upload(input) {
    if(busy||!current)return;
    const files=[...input.files];input.value='';if(!files.length)return;
    const d=this.draft(),id=current.id;
    if(d.media_ids.length+files.length>8){this.reportState('В одном отчёте можно выбрать до 8 файлов.',true);return;}
    if(files.some(f=>f.size>25*1024*1024)){this.reportState('Один файл — не больше 25 МБ. Сократите видео и попробуйте снова.',true);return;}
    busy=true;this.disableReport(true);
    try {
      for(let i=0;i<files.length;i++) {
        this.reportState(`Загружаю ${i+1} из ${files.length}…`);
        const body=new FormData();body.append('file',files[i]);
        const res=await api('requests/'+id+'/media',{method:'POST',body});
        this.media.push(res.item);d.media_ids.push(res.item.id);this.evidence();
      }
      this.reportState('Файлы сохранены. Добавьте результат работы и сохраните отчёт.');
    } catch(e){this.reportState(e.message+' Уже загруженные файлы сохранены.',true);}
    finally{busy=false;this.disableReport(false);}
  },
  disableReport(value) { document.querySelectorAll('#work-report button,#work-report input,#work-report textarea,#work-report select,#new-task,[data-status],[data-back]').forEach(el=>el.disabled=value); },
  async submitReport(event) {
    event.preventDefault();if(busy)return;
    const d=this.draft();if(!d.media_ids.length){this.reportState('Приложите или выберите хотя бы одно фото или видео.',true);return;}
    if(!d.comment.trim()){this.reportState('Опишите выполненную работу.',true);return;}
    const id=current.id;busy=true;this.disableReport(true);this.reportState('Сохраняю отчёт…');
    try {
      const close=event.submitter?.value==='close';
      await api('requests/'+id+'/report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...d,close,expected_updated_at:current.updated_at})});
      this.drafts.delete(id);this.summary=null;await loadDetail(id);
      message.textContent=close?'Отчёт сохранён. Заявка закрыта.':current?.service?.phase==='completed'?'Отчёт отправлен руководителю на проверку.':'Отчёт сохранён в истории заявки.';
    } catch(e){this.reportState(e.message+' Файлы уже сохранены. Текст остаётся в форме — повторите отправку.',true);}
    finally{busy=false;this.disableReport(false);}
  },
  showMedia(id) {
    const m=this.media.find(m=>m.id===id);if(!m)return;
    let dialog=document.getElementById('service-viewer');
    if(!dialog){dialog=document.createElement('dialog');dialog.id='service-viewer';dialog.className='service-viewer';document.body.append(dialog);dialog.addEventListener('close',()=>{dialog.querySelectorAll('video').forEach(v=>v.pause());dialog.innerHTML='';});}
    dialog.innerHTML=`<div class="service-viewer-header"><b>${m.kind==='video'?'Видео':'Фото'} по заявке</b><button type="button" aria-label="Закрыть просмотр">×</button></div>${m.kind==='video'?`<video controls playsinline preload="metadata" src="${esc(m.url)}"></video>`:m.mime_type==='image/heic'?'<p>Формат HEIC может не поддерживаться браузером. Откройте оригинал.</p>':`<img src="${esc(m.url)}" alt="Фото по заявке">`}<a href="${esc(m.url)}" target="_blank" rel="noopener">Открыть оригинал</a>`;
    dialog.querySelector('button').onclick=()=>dialog.close();dialog.showModal();
  }
};
document.addEventListener('click',event=>{
  if(busy&&event.target.closest('a')){event.preventDefault();return;}
  const button=event.target.closest('button');if(!button)return;
  if(button.dataset.viewMedia)serviceRequestUI.showMedia(button.dataset.viewMedia);
  if(busy)return;
  if(button.hasAttribute('data-open-report'))serviceRequestUI.openReport();
  if(button.dataset.pick)document.getElementById(button.dataset.pick)?.click();
});
document.addEventListener('change',event=>{
  const input=event.target;if(input.type==='file'&&input.id.startsWith('report-'))serviceRequestUI.upload(input);
  if(input.name==='evidence'){
    const d=serviceRequestUI.draft();const ids=[...document.querySelectorAll('input[name=evidence]:checked')].map(el=>el.value);
    if(ids.length>8){input.checked=false;serviceRequestUI.reportState('Можно выбрать до 8 файлов.',true);return;}
    d.media_ids=ids;
  }
  if(input.name==='cause'&&input.closest('#work-report-form'))serviceRequestUI.draft().cause=input.value;
});
document.addEventListener('input',event=>{if(event.target.name==='comment'&&event.target.closest('#work-report-form'))serviceRequestUI.draft().comment=event.target.value;});
document.addEventListener('submit',event=>{if(event.target.id==='work-report-form')serviceRequestUI.submitReport(event);});
