'use strict';
const $=s=>document.querySelector(s),esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let catalog=null,state=null,busy=false;
const shortDate=day=>day?new Intl.DateTimeFormat('ru-RU',{day:'numeric',month:'short'}).format(new Date(day.slice(0,10)+'T12:00:00')):'После текущего шага';
const longDate=day=>new Intl.DateTimeFormat('ru-RU',{day:'numeric',month:'long',year:'numeric'}).format(new Date(day+'T12:00:00'));
const message=text=>$('#message').textContent=text||'';
const savedKey=project=>'entryx_flow_console_run:'+project;
async function api(path,body){
 const response=await fetch('/api/flow-console/'+path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
 const data=await response.json();if(!response.ok)throw Error(typeof data.detail==='string'?data.detail:'Проверьте заполненные поля');return data;
}
async function work(action){
 if(busy)return;busy=true;$('#console').setAttribute('aria-busy','true');message('');
 try{await action();}catch(error){message(error.message);}finally{busy=false;$('#console').setAttribute('aria-busy','false');}
}
function remember(){localStorage.setItem(savedKey(state.project.id),state.id);localStorage.setItem('entryx_flow_console_last',state.id);}
function timelineItem(task,done=false){return `<div class="timeline-item ${done?'done':''}"><span class="timeline-marker" aria-hidden="true">${done?'✓':'○'}</span><div class="timeline-copy"><b>${esc(task.person)}</b><div class="timeline-title">${esc(task.title)}</div><small>${esc(task.stage_label)}${task.step?' · '+esc(task.step):''}</small></div><time>${task.available_on?shortDate(task.available_on):task.due?shortDate(task.due):''}</time></div>`;}
function fieldHTML(field){
 const label=esc(field.label||field.key),name=esc(field.key);let value=field.value??'';
 if(field.type==='bool'&&typeof value==='boolean')value=field.choices?.[value?0:1]||'';
 let input;
 if(field.choices)input=`<select name="${name}"><option value="">Выберите…</option>${field.choices.map(choice=>`<option value="${esc(choice)}" ${String(choice)===String(value)?'selected':''}>${esc(choice)}</option>`).join('')}</select>`;
 else input=`<input name="${name}" type="${field.type==='date'?'date':field.type==='time'?'time':field.type==='number'?'number':'text'}" ${field.type==='number'?'step="any"':''} value="${esc(value)}" maxlength="2000">`;
 return `<label class="phone-field">${label}${input}</label>`;
}
function taskHTML(task){return `<article class="phone-card" data-task="${esc(task.id)}"><small>СЕЙЧАС · ${esc(task.step)}</small><p class="phone-project">${esc(state.project.name)}</p><h4>${esc(task.title)}</h4>${task.body?`<p class="phone-body">${esc(task.body)}</p>`:''}<form data-task-form="${esc(task.id)}">${task.fields.map(fieldHTML).join('')}${task.checks.map((check,i)=>`<label class="phone-check"><input type="checkbox" data-check="${i}"><span>${esc(check)}</span></label>`).join('')}${task.fields.length||task.checks.length?'<button type="button" class="phone-example" data-example>Заполнить пример</button>':''}${task.options.some(o=>o.reason)?'<label class="phone-field">Причина / замечания<textarea data-reason maxlength="2000" placeholder="Для возврата или замечаний"></textarea></label>':''}<label class="phone-check"><input type="checkbox" data-test-documents checked><span>Использовать тестовые файлы</span></label><div class="phone-actions">${task.options.map((o,i)=>`<button type="button" data-answer="${i}">${esc(o.label)}</button>`).join('')}</div></form><div class="phone-deadline">${task.due?'Срок: '+shortDate(task.due):'Срок по процессу не задан'} · ${task.blocking?'Держит переход':'Параллельная дорожка'}</div></article>`;}
function render(){
 $('#project-date').textContent=longDate(state.date);$('#real-date').textContent='Реальная дата: '+new Intl.DateTimeFormat('ru-RU',{day:'numeric',month:'long',year:'numeric',timeZone:'Asia/Bishkek'}).format(new Date(state.real_date));
 $('#previous-day').disabled=state.date<=state.start_date;$('#next-action').disabled=!state.next_date;
 $('#next-hint').textContent=state.next_date?'Следующая дата: '+shortDate(state.next_date):'Для перехода подтвердите действие сотрудника.';
 $('#stage-phase').textContent=state.project.stage_label;$('#stage-select').value=state.project.stage;
 $('#held').hidden=!state.held;$('#held').textContent=state.held||'';
 $('#completed').innerHTML=state.completed.length?state.completed.slice(-6).map(t=>timelineItem(t,true)).join(''):'<p class="empty-small">Пока нет завершённых действий</p>';
 const roles=new Map();for(const task of state.current){if(!roles.has(task.role))roles.set(task.role,[]);roles.get(task.role).push(task);}
 $('#parallel-count').textContent=roles.size?roles.size+' '+(roles.size===1?'участник':'участника')+(roles.size>1?' · параллельно':''): 'Нет активных действий';
 $('#current-actions').innerHTML=state.current.length?`<div class="parallel-group"><div class="parallel-label">${state.current.length>1?'ПАРАЛЛЕЛЬНО · СЕЙЧАС':'ТЕКУЩЕЕ ДЕЙСТВИЕ'}</div>${state.current.map(t=>timelineItem(t)).join('')}</div>`:'<p class="empty-small">'+(state.planned.length?'Ожидание даты запланированной задачи':'Активных задач нет')+'</p>';
 $('#future-actions').innerHTML=state.planned.map(t=>timelineItem(t)).join('')+state.future.map(group=>`<div class="future-group"><p>${esc(group.stage_label)}</p>${group.tasks.slice(0,8).map(t=>timelineItem(t)).join('')}${group.tasks.length>8?`<details class="future-more"><summary>Ещё ${group.tasks.length-8} шагов</summary>${group.tasks.slice(8).map(t=>timelineItem(t)).join('')}</details>`:''}</div>`).join('');
 $('#phones').innerHTML=roles.size?[...roles.values()].map(tasks=>`<div class="phone-column"><div class="phone-label">${esc(tasks[0].person)} <span>· ${esc(tasks[0].role_name)}</span></div><div class="phone"><div class="phone-date">${esc(shortDate(state.date))} · ${esc(tasks[0].person)}</div><h3>Сегодня</h3><div class="phone-scroll">${tasks.map(taskHTML).join('')}${state.current.some(t=>t.role!==tasks[0].role)?`<p class="phone-draft-note">Параллельно работают: ${esc([...new Set(state.current.filter(t=>t.role!==tasks[0].role).map(t=>t.person))].join(', '))}</p>`:''}</div><div class="phone-compose">Предпросмотр задач · тестовая среда</div></div></div>`).join(''):`<div class="empty"><b>${state.planned.length?'Ждём следующую дату':'На этом этапе всё'}</b>${state.next_date?'Нажмите «К следующему действию»: '+esc(shortDate(state.next_date)):state.held?esc(state.held):'Выберите другой этап для проверки.'}</div>`;
 $('#events').innerHTML=state.events.map(event=>`<article class="event ${esc(event.kind)}"><time>${esc(shortDate(event.at))} · ${new Intl.DateTimeFormat('ru-RU',{hour:'2-digit',minute:'2-digit',timeZone:'Asia/Almaty'}).format(new Date(event.at))}</time><span class="event-stage">${esc(event.phase)}${event.phase?' · ':''}${esc(event.stage_label)}${event.step?' · '+esc(event.step):''}</span><p>${esc(event.text)}</p></article>`).join('');
 $('#phase-strip').innerHTML=catalog.phases.map(phase=>`<button class="phase-chip ${phase.stages.includes(state.project.stage)?'current':''}" data-phase="${esc(phase.stages[0])}">${esc(phase.name)}</button>`).join('');
 const dateKeys=['productionDue','readyDate','borderDate','paymentDue','factoryAdvanceDue'];
 const flags=['needCustomerAdvance','customerAdvancePaid','needFactoryAdvance','moneyReady','biGroup','techDoors'];
 $('#deal-settings').innerHTML=dateKeys.filter(k=>catalog.fields[k]).map(k=>`<label>${esc(catalog.fields[k])}<input type="date" name="${esc(k)}" value="${esc(String(state.fields[k]||'').slice(0,10))}"></label>`).join('')+flags.filter(k=>catalog.flags[k]).map(k=>`<label class="flag"><input type="checkbox" name="${esc(k)}" ${state.fields[k]?'checked':''}>${esc(catalog.flags[k])}</label>`).join('');
 remember();
}
async function updateRun(path,body){state=await api('runs/'+state.id+'/'+path,{revision:state.revision,...body});render();}
async function loadRun(id){state=await api('runs/'+id);if([...$('#project-select').options].some(o=>o.value===state.project.id))$('#project-select').value=state.project.id;render();}
async function startRun(){state=await api('runs',{project:$('#project-select').value});render();await refreshSaved();}
async function refreshSaved(){const d=await api('catalog');catalog.runs=d.runs;$('#saved-select').innerHTML='<option value="">Выбрать сохранённую…</option>'+d.runs.map(r=>`<option value="${esc(r.id)}">${esc(r.name)} · ${esc(shortDate(r.date))}</option>`).join('');}
document.addEventListener('click',event=>{
 const button=event.target.closest('button');if(!button)return;
 if(button.dataset.clock)work(()=>updateRun('clock',{action:button.dataset.clock}));
 if(button.dataset.phase){$('#stage-select').value=button.dataset.phase;message('Выбран этап «'+$('#stage-select').selectedOptions[0].textContent+'». Нажмите «Начать с этапа».');}
 if(button.hasAttribute('data-example')){
  const form=button.closest('form'),task=state.current.find(t=>t.id===form.dataset.taskForm);
  for(const field of task.fields){const input=form.elements.namedItem(field.key);if(!input||input.value)continue;
   if(field.choices)input.value=field.choices[0];else if(field.type==='date'){const d=new Date(state.date+'T12:00:00');d.setDate(d.getDate()+30);input.value=d.toISOString().slice(0,10);}else if(field.type==='time')input.value='10:00';else if(field.type==='number')input.value=String(Math.max(field.min||0,100));else if(/email|почт/i.test(field.key+' '+field.label))input.value='test@example.com';else if(/телефон|phone|contact/i.test(field.key+' '+field.label))input.value='+77000000000';else if(/бин|инн/i.test(field.label))input.value='123456789012';else if(/url|link|ссыл/i.test(field.key+' '+field.label))input.value='https://example.com';else input.value='Тестовые данные';
  }form.querySelectorAll('[data-check]').forEach(check=>check.checked=true);
 }
 if(button.hasAttribute('data-answer'))work(async()=>{
  const form=button.closest('form'),task=state.current.find(t=>t.id===form.dataset.taskForm);
  const fields=Object.fromEntries(task.fields.map(field=>[field.key,form.elements.namedItem(field.key).value]));
  await updateRun('answer',{task_id:task.id,option:Number(button.dataset.answer),fields,reason:form.querySelector('[data-reason]')?.value||'',test_documents:form.querySelector('[data-test-documents]').checked,checks:[...form.querySelectorAll('[data-check]:checked')].map(check=>task.checks[Number(check.dataset.check)])});
 });
});
$('#new-run').onclick=()=>work(startRun);
$('#project-select').onchange=()=>work(async()=>{const id=localStorage.getItem(savedKey($('#project-select').value));if(id){try{await loadRun(id);return;}catch{}}await startRun();});
$('#saved-select').onchange=()=>{if($('#saved-select').value)work(()=>loadRun($('#saved-select').value));};
$('#jump-stage').onclick=()=>work(()=>updateRun('deal',{stage:$('#stage-select').value,fields:{}}));
$('#deal-form').onsubmit=event=>{event.preventDefault();work(async()=>{const fields={};for(const input of event.target.querySelectorAll('input[name]'))fields[input.name]=input.type==='checkbox'?input.checked:input.value;await updateRun('deal',{fields});});};
work(async()=>{
 catalog=await api('catalog');$('#project-select').innerHTML=['Демонстрация','Копии из CRM'].map((label,i)=>`<optgroup label="${label}">${catalog.projects.filter(p=>p.demo===!i).map(p=>`<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('')}</optgroup>`).join('');
 $('#stage-select').innerHTML=catalog.stages.map(s=>`<option value="${esc(s.key)}">${esc(s.label)}</option>`).join('');
 const id=localStorage.getItem('entryx_flow_console_last');if(id){try{await loadRun(id);}catch{await startRun();}}else await startRun();
 await refreshSaved();if(catalog.warning)message(catalog.warning);
});
