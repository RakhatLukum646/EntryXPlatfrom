/* DoorApp presentation and work reports. Source records remain in Supabase. */
window.serviceRequestUI = {
  media: [], drafts: new Map(), summary: null, viewer: null,
  today() { return new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Almaty',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date()); },
  dashboard:null, dashboardLoading:new Set(),
  async loadDashboard(g){
    const analyticsPromise=api('business/analytics').catch(()=>null);
    const [fresh,visits,summary,business]=await Promise.all([api('requests?status=all&phase=new&limit=5'),api('visits/today?limit=5'),api('summary').catch(()=>null),api('business/objects').catch(()=>null)]);
    if(g!==generation)return false;
    this.dashboard={fresh,visits,business,analytics:null};this.summary=summary;items=fresh.items;hasMore=false;this.renderDashboard();
    analyticsPromise.then(analytics=>{if(g===generation&&filter==='active'&&view==='requests'&&this.dashboard){this.dashboard.analytics=analytics;const value=content.querySelector('[data-overdue-count]');if(value)value.textContent=analytics?.totals?.overdue??'—';}});
    return true;
  },
  async moreDashboard(section){
    if(this.dashboardLoading.has(section)||!this.dashboard)return;
    const g=generation,part=this.dashboard[section];this.dashboardLoading.add(section);
    const button=document.querySelector(`[data-dashboard-more="${section}"]`);if(button){button.disabled=true;button.textContent='Загружаю…';}
    try{
      const path=section==='fresh'?'requests?status=all&phase=new':'visits/today?';
      const next=await api(path+'&limit=5&offset='+part.items.length);
      if(g!==generation||view!=='requests'||filter!=='active')return;
      const seen=new Set(part.items.map(r=>r.id));part.items.push(...next.items.filter(r=>!seen.has(r.id)));part.has_more=next.has_more;
      if(section==='visits')part.total=next.total;
      this.renderDashboard();
    }catch(e){if(g===generation)message.textContent=e.message;}
    finally{this.dashboardLoading.delete(section);if(button?.isConnected){button.disabled=false;button.textContent='Показать ещё';}}
  },
  renderDashboard(){
    const d=this.dashboard;if(!d)return;
    const day=new Date(d.visits.date+'T12:00:00+05:00').toLocaleDateString('ru-RU',{timeZone:'Asia/Almaty',weekday:'long',day:'numeric',month:'long'});
    const team=new Map();d.visits.items.forEach(r=>{const name=r.service?.assignee_name||'Не назначен';team.set(name,(team.get(name)||0)+1);});
    const warranty=(d.business?.alerts||[]).filter(a=>a.kind==='warranty');
    const overdue=d.analytics?.totals?.overdue;
    content.innerHTML=`<div class="service-eyebrow">${esc(day)}</div><h1>Сервис</h1><div class="service-stats">${[['active','активных',this.summary?.active],['overdue','просрочены',overdue],['closed_week','закрыто за неделю',this.summary?.closed_week]].map(([key,label,value])=>`<div class="service-stat ${key==='overdue'?'is-alert':''}"><b ${key==='overdue'?'data-overdue-count':''}>${value==null?'—':esc(value)}</b><span>${label}</span></div>`).join('')}</div>${switchHTML()}<div class="service-filters service-dashboard-links"><button data-filter="all">Все заявки →</button><button data-filter="phase:completed">Отчёты на проверке →</button></div><section class="service-dashboard-section" aria-label="Новые заявки"><div class="service-section-title"><h2>Новые заявки</h2><span>${this.summary?esc(this.summary.new)+' ждут решения':d.fresh.items.length+' на странице'}</span></div><div class="service-list">${d.fresh.items.map(r=>`<article class="service-incoming ${r.contract?.overdue?'is-overdue':''}">${this.card(r)}<div class="service-incoming-footer">${!readOnly?`<button class="service-button primary" data-dashboard-accept="${esc(r.id)}">${r.contract?.object?.warranty_status==='expired'?'Принять · платный выезд':'Принять'}</button><button class="service-button service-reject" disabled title="Отклонение пока не поддерживается сервером">Отклонить</button>`:''}</div></article>`).join('')||'<div class="service-empty"><b>Новых заявок нет</b>Новые заявки появятся здесь.</div>'}</div>${d.fresh.has_more?'<button class="service-button service-more" data-dashboard-more="fresh">Показать ещё заявки</button>':''}</section><section class="service-dashboard-section" aria-label="Выезды сегодня"><div class="service-section-title"><h2>Выезды сегодня</h2></div><p class="service-sub">${[...team].map(([name,count])=>esc(name)+' '+count).join(' · ')||'Нет назначенных выездов'}</p><div class="service-visit-list">${d.visits.items.map(r=>`<button class="service-today-visit ${r.contract?.overdue?'is-overdue':''}" data-request="${esc(r.id)}"><span class="service-visit-time">${r.service?.visit_at?esc(serviceWorkflowUI.time(r.service.visit_at)):'—'}</span><span class="service-visit-copy"><b>${esc([r.complex?.name,r.apartment?.number?'кв. '+r.apartment.number:''].filter(Boolean).join(' · ')||place(r)||'Сервисная заявка')}</b><span>${esc(r.service?.work_plan||r.problem||title(r))}</span><small>${esc(r.service?.assignee_name||'Исполнитель не назначен')}${r.service?.helper?' · нужен второй человек':''}</small>${r.contract?.overdue?'<em>Просрочен срок по контракту</em>':''}</span><span aria-hidden="true">→</span></button>`).join('')||'<div class="service-empty"><b>На сегодня выездов нет</b>Назначьте дату и исполнителя в карточке заявки.</div>'}</div>${d.visits.has_more?'<button class="service-button service-more" data-dashboard-more="visits">Показать ещё выезды</button>':''}</section>${warranty.length?`<section class="service-warranty-alerts"><h2>Гарантии</h2>${warranty.map(a=>`<a href="${esc(serviceLink('/service/business'))}"><span>Срок гарантии</span><b>${esc(a.text)}</b><small>Посмотреть условия объекта →</small></a>`).join('')}</section>`:''}<p class="service-sub service-day-note">${esc(d.visits.date)} · время Казахстана (UTC+5)</p>`;
  },
  typeTag(r) { return r.type==='warranty'?'<span class="service-tag warranty">Гарантийная</span>':r.type==='paid'?'<span class="service-tag paid">Платная</span>':''; },
  contractLines(r){
    const c=r.contract||{},o=c.object||{},w=o.warranty_status;
    return `${w?`<span class="service-contract-line ${w==='expired'?'is-alert':''}"><b>Гарантия:</b> ${w==='expired'?'закончилась ':w==='active'?'до ':'условия: '}${esc(o.warranty_end?date(o.warranty_end):'не указаны')}</span>`:''}${c.due_date?`<span class="service-contract-line ${c.overdue?'is-alert':''}"><b>Срок по контракту:</b> до ${esc(date(c.due_date))}${c.overdue?' · просрочена':''}</span>`:''}`;
  },
  card(r) {
    const location=[r.complex?.name,r.apartment?.number?'кв. '+r.apartment.number:''].filter(Boolean).join(' · ')||r.city||'Сервисная заявка';
    const c=r.contract||{},o=c.object||{};
    const sources={manual:'Вручную',phone:'Звонок',email:'Почта',whatsapp:'WhatsApp жильца',aula:'AULA'};
    const source=sources[c.source]||(serviceSource==='entryx'?'Entryx':'DoorApp');
    return `<button class="service-card ${c.overdue?'is-overdue':''}" data-request="${esc(r.id)}"><span class="service-card-top"><b>${esc(location)}</b><small>${esc(source)}</small></span><h3>${esc(r.problem||title(r))}</h3>${r.address?`<span class="service-card-place">${esc(r.address)}</span>`:''}<span class="service-meta">${status(r)}${this.typeTag(r)}${r.urgency==='urgent'?'<span class="service-urgent">Срочно</span>':''}${o.contract_number?`<span>${esc(o.contract_number)}</span>`:''}</span>${this.contractLines(r)}${serviceWorkflowUI.meta(r)}<span class="service-card-bottom"><span class="service-card-date">${r.service?.visit_at?'Выезд: '+esc(serviceWorkflowUI.when(r.service.visit_at)):r.planned_date?'Запланировано: '+esc(date(r.planned_date)):'Дата не назначена'}</span><span class="service-card-open">Открыть →</span></span></button>`;
  },
  renderList() {
    if(serviceWorkflowUI.tech()){serviceWorkflowUI.renderToday();return;}
    if(filter==='active'&&this.dashboard){this.renderDashboard();return;}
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
    if(serviceWorkflowUI.tech())serviceWorkflowUI.renderTech(data);
    else serviceWorkflowUI.renderLead(data);
  },
  attachments(r){
    const canUpload=!readOnly&&!['closed','cancelled'].includes(r.status)&&(serviceIdentity.role==='lead'||['assigned','working','problem'].includes(r.service?.phase));
    return `<section class="service-request-attachments"><h2>Фото и видео по заявке</h2><div id="request-attachments-list">${this.media.length?this.mediaTiles(this.media):'<p class="service-sub">Вложений пока нет.</p>'}</div>${canUpload?'<div class="service-actions"><button class="service-button" type="button" data-pick="request-photo-gallery">Прикрепить фото</button><button class="service-button" type="button" data-pick="request-photo-camera">Снять фото</button></div><input type="file" id="request-photo-gallery" accept="image/*" multiple hidden><input type="file" id="request-photo-camera" accept="image/*" capture="environment" hidden><p class="service-sub">Фото сохраняются в этой заявке. До 8 файлов за раз, каждый до 25 МБ.</p>':''}<p id="attachment-state" class="service-report-state" role="status" aria-live="polite"></p></section>`;
  },
  async uploadAttachments(input){
    if(busy||!current)return;
    const files=[...input.files];input.value='';if(!files.length)return;
    const state=document.getElementById('attachment-state');
    if(files.length>8){state.textContent='Можно прикрепить до 8 фото за раз.';return;}
    if(files.some(f=>f.size>25*1024*1024)){state.textContent='Один файл — не больше 25 МБ.';return;}
    const id=current.id,buttons=[...content.querySelectorAll('button:not(:disabled)')];state.classList.remove('error');busy=true;buttons.forEach(b=>b.disabled=true);
    try{
      for(let i=0;i<files.length;i++){
        state.textContent=`Загружаю фото ${i+1} из ${files.length}…`;
        const body=new FormData();body.append('file',files[i]);
        const result=await api('requests/'+id+'/media?stage=before',{method:'POST',body});this.media.push(result.item);
        const host=document.getElementById('request-attachments-list');if(host)host.innerHTML=this.mediaTiles(this.media);
      }
      state.textContent='Фото прикреплены к заявке.';
    }catch(e){state.classList.add('error');state.textContent=e.message+' Уже загруженные фото сохранены.';}
    finally{busy=false;buttons.forEach(b=>{if(b.isConnected)b.disabled=false;});}
  },
  draft() { if(!this.drafts.has(current.id))this.drafts.set(current.id,{id:crypto.randomUUID(),comment:'',cause:'unknown',media_ids:[]});return this.drafts.get(current.id); },
  reportForm(r) {
    if(readOnly||['closed','cancelled'].includes(r.status))return '';
    return `<section class="service-panel service-report" id="work-report" hidden><h2>Фото/видеоотчёт</h2><p class="service-report-hint">Приложите результат работы. Файлы сохраняются в заявке. До 8 файлов в отчёте, каждый до 25 МБ.</p><form id="work-report-form" class="service-form"><div class="service-actions"><button class="service-button primary" type="button" data-pick="report-photo">Снять фото</button><button class="service-button" type="button" data-pick="report-video">Видео</button><button class="service-button" type="button" data-pick="report-gallery">Из галереи</button></div><input id="report-photo" type="file" accept="image/*" capture="environment" hidden><input id="report-video" type="file" accept="video/*" capture="environment" hidden><input id="report-gallery" type="file" accept="image/*,video/*" multiple hidden><div id="report-evidence"></div><div class="service-report-state" id="report-state" role="status" aria-live="polite"></div><label>Что выполнено<textarea name="comment" required maxlength="4000" placeholder="Опишите работу и результат"></textarea></label><fieldset class="service-report-causes"><legend>В чём была причина?</legend><label><input type="radio" name="cause" value="installation" required>Монтаж</label><label><input type="radio" name="cause" value="factory" required>Завод</label><label><input type="radio" name="cause" value="resident" required>Жилец</label></fieldset><div class="service-actions">${r.service?.assignee_id?'<button class="service-button primary" type="submit" name="action" value="send">Отправить на проверку</button>':'<button class="service-button" type="submit" name="action" value="save">Сохранить отчёт</button><button class="service-button primary" type="submit" name="action" value="close">Сохранить и закрыть</button>'}</div></form></section>`;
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
  const input=event.target;if(input.type==='file'&&input.id.startsWith('request-photo-'))serviceRequestUI.uploadAttachments(input);
  if(input.type==='file'&&input.id.startsWith('report-'))serviceRequestUI.upload(input);
  if(input.name==='evidence'){
    const d=serviceRequestUI.draft();const ids=[...document.querySelectorAll('input[name=evidence]:checked')].map(el=>el.value);
    if(ids.length>8){input.checked=false;serviceRequestUI.reportState('Можно выбрать до 8 файлов.',true);return;}
    d.media_ids=ids;
  }
  if(input.name==='cause'&&input.closest('#work-report-form'))serviceRequestUI.draft().cause=input.value;
});
document.addEventListener('input',event=>{if(event.target.name==='comment'&&event.target.closest('#work-report-form'))serviceRequestUI.draft().comment=event.target.value;});
document.addEventListener('submit',event=>{if(event.target.id==='work-report-form')serviceRequestUI.submitReport(event);});

document.addEventListener('click',event=>{
  const button=event.target.closest('button');if(!button)return;
  if(button.dataset.dashboardMore)serviceRequestUI.moreDashboard(button.dataset.dashboardMore);
  if(button.dataset.dashboardAccept&&!busy){
    const row=serviceRequestUI.dashboard?.fresh.items.find(r=>r.id===button.dataset.dashboardAccept);
    if(row){current=row;serviceWorkflowUI.command('accept');}
  }
});
