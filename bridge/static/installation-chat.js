// The project thread uses the same signed-in role, documents and versioned actions as the dossier.
const isThread=()=>!/^#(?:[2-9]|1[0-8])$/.test(location.hash)
const hrefFor=k=>'/installation?deal_id='+encodeURIComponent(k)
const tag=(name,body)=>'<div class="'+name+'">'+body+'</div>'
const arrow='<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M15 5l-7 7 7 7"/></svg>'
const when=v=>new Date(v).toLocaleString('ru',{timeZone:'Asia/Qyzylorda',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'})
function bar(title,subtitle,back,tools=''){
 return '<header class="ih"><a aria-label="Назад" id="goBack" href="'+back+'">'+arrow+'</a><div><h1>'+esc(title)+'</h1><small>'+esc(subtitle)+'</small></div>'+tools+'</header>'
}
const cap=t=>tag('icap',esc(t))
const chip=(d)=>'<a class="ifile" href="/files/'+encodeURIComponent(d.id)+'" target="_blank" rel="noopener"><span>▧</span><b>'+esc(d.name)+'</b><small>'+Math.ceil(d.size/1024)+' КБ</small></a>'
function homeScreen(data){
 const all=location.hash==='#all', alerts=location.hash==='#alerts'
 const n=Number(location.hash.match(/^#stage-(\d)$/)?.[1])
 const items=data.items.filter(d=>all||d.involved)
 const grouped=data.stages.map((title,i)=>({title,i:i+1,items:items.filter(p=>p.index===i+1)}))
 const tasks=items.flatMap(p=>p.tasks.map(t=>({p,t})))
 const row=(p,t)=>{
  const hint=t?'Шаг '+t.step+' · '+p.name:[p.paused?'Приостановлен':data.stages[p.index-1],p.count?p.count+' дверей':'',p.crew,p.order?'№ '+p.order:''].filter(Boolean).join(' · ')
  return '<a class="irow" href="'+hrefFor(p.id)+(t?'#step-'+t.key:'')+'"><i>'+esc(p.name.replace(/^ЖК\s+/,'')[0])+'</i><span><b>'+esc(t?t.label:p.name)+'</b><small class="'+(p.paused?'warn':'')+'">'+esc(hint)+'</small></span>'+(t?'<em>›</em>':p.tasks.length?'<strong>'+p.tasks.length+'</strong>':'')+'</a>'
 }
 const rail=tag('irail',grouped.filter(g=>all||g.i>=4||g.items.length).map(g=>'<a class="'+(n===g.i?'chosen':g.items.length?'warm':'')+'" href="'+(n===g.i?'#':'#stage-'+g.i)+'"><b>'+g.items.length+'</b>'+esc(g.title)+'</a>').join(''))
 const count=items.length,plural=new Intl.PluralRules('ru').select(count)
 const claims=items.flatMap(p=>(p.claims||[]).map(t=>row({...p,name:p.name+' · '+t.door+' · '+t.status})))
 const mine=(claims.length?cap('Рекламации · Юлия')+claims.join(''):'')+cap('Мои дела в монтаже')+(tasks.map(x=>row(x.p,x.t)).join('')||tag('iempty','<b>Дел по монтажу нет</b><small>Здесь появятся следующие шаги для вашей роли.</small>'))
 const body=grouped.reverse().filter(g=>!n||n===g.i).map(g=>g.items.length?cap(g.title+' · '+g.items.length)+g.items.map(p=>row(p)).join(''):'').join('')
 const header=bar(alerts?'Уведомления':'Монтаж',alerts?'Монтаж':count+' '+({one:'объект',few:'объекта'}[plural]||'объектов')+' · '+(all?'все сделки':'по объектам CRM'),alerts||all||n?'/installation':data.foreman?'#logout':'/app',!alerts&&!all&&!data.foreman?'<a href="#all">Все сделки</a>':'')
 $('v4').innerHTML=header+(alerts?'<div id="ialerts"></div>':rail+(!n&&!all?mine:'')+(body||tag('iempty','В этой группе пока нет объектов.')))+
 '<nav class="inav"><a href="'+(data.foreman?'/installation':'/app')+'"><svg width="22" height="22" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.7"><rect x="3" y="3" width="18" height="18" rx="4"/><path d="m7 12 4 4 6-8"/></svg><small>Сегодня</small></a><a href="#alerts"><svg width="22" height="22" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.7"><path d="M4 17h16l-2-4V9a6 6 0 0 0-12 0v4zM10 20q2 3 4 0"/></svg><small>Уведомления <b id="inboxCount"></b></small></a></nav>'
 if(data.foreman&&!alerts&&!n&&!all){
  $('goBack').textContent='Выйти'
  $('goBack').onclick=async e=>{e.preventDefault();await fetch('/api/logout',{method:'POST'});location.href='/login'}
 }
 $('v4').querySelector('.chosen')?.scrollIntoView({inline:'center',block:'nearest'})
}
const prompts={
 layout:'Укажите бригаду, количество фурнитуры и номера дверей из раскладки ПТО.',
 start:'Проверьте документы и готовность объекта к выходу бригады.',
 brief:'Пройдите инструктаж по технике безопасности у заказчика. Загрузите подтверждение.',
 meet:'Познакомьтесь с ИТР объекта. Укажите представителя и проверьте проект.',
 verify:'Сверьте двери и фурнитуру с актом приёма-передачи и ведомостью. Проверьте упаковку.',
 resolve:'Разберите расхождение с бригадиром. После решения бригада повторит приёмку.',
 transfer:'Подпишите внутренний акт передачи и загрузите скан.',
 supply:'Выдайте бригаде фурнитуру и ЗИП. Приложите подписанный акт.',
 day:'Отметьте установленные двери по плану ПТО. Для остальных укажите причины.',
 daily:'Загрузите промежуточный акт за смену. Сверьте количество и подписи.',
 pack:'Проверьте упаковку установленных дверей.',
 defect:'Укажите дверь, приложите фото двери целиком, фото дефекта и видео с этикеткой.',
 send_claim:'Передайте рекламацию заводу вручную и подтвердите отправку.',
 claim:'Внесите решение завода по рекламации.',
 commission:'Загрузите акт комиссии о вскрытии. Проверьте состав участников и подписи.',
 lift:'Все двери по плану установлены. Подтвердите подъём.',
 submit:'Загрузите акты скрытых работ и исполнительную схему.',
 invoice:'Отправьте заказчику АВР и счёт на остаток. Приложите копии.',
 terms:'Заполните гарантию и условия обслуживания из договора.',
 sign:'Подпишите трёхсторонний акт и закрывающие документы. Загрузите скан.',
 finish:'Загрузите и проверьте комплект сдачи ЖК. После подтверждения объект передаётся в сервис.',
}
const buttons={brief:'Загрузить',meet:'Познакомился',verify:'Всё сошлось',transfer:'Загрузить',supply:'Выдал по акту',day:'Отправить отчёт',daily:'Загрузить',claim:'Подтвердить',invoice:'Отправил сам',terms:'Сохранить',lift:'Двери подняты по плану'}
function ticketList(op){
 return Object.entries(flow.state.tickets).filter(([,t])=>{
  if(t.next==='claim')return op===(t.sent||t.claim?'claim':'send_claim')
  return t.next===op
 })
}
function card(op){
 const s=flow.state,v=flow.ops[op],p=record.project
 if(!v)return ''
 const kinds=v[4].split(' ').filter(Boolean)
 if(op==='meet'&&v[3].includes('project'))kinds.push('project')
 if(op==='sign'&&s.ks2)kinds.push('ks2')
 if(op==='request')kinds.push('transfer')
 if(op==='finish')kinds.push(...flow.final,...(s.ks2?['ks2']:[]))
 const fields=v[3].split(' ').map(k=>{
  if(k==='ticket')return '<label>Задача<select name="ticket" required>'+ticketList(op).map(([key,t])=>option(key,'№ '+key+' · '+(t.item||t.door)+' · '+(t.day||t.need))).join('')+'</select></label>'
  if(op==='claim'&&k==='sent'&&ticketList(op).every(([,t])=>t.sent||t.claim))return '<input name="sent" type="hidden" value="yes">'
  return field(k,op)
 }).join('')
 const files=kinds.map(k=>{
  const name='install_'+k
  const found=record.docs.filter(d=>d.kind===name&&(!s.used.includes(d.id)||['finish','terms'].includes(op)))
  const pick=record.writable.includes(name)?'<label class="ipick">＋ '+esc(record.types[name])+'<input data-file="'+k+'" type="file" accept="'+(k==='label'?'.mp4,.mov':k==='door'||k==='defect'?'.jpg,.jpeg,.png':'.pdf,.png,.jpg,.jpeg')+'"></label>':''
  return found.map(d=>chip(d)+(d.synced?'':'<small class="warn">Нет подтверждения CRM. Повторите отправку в документах.</small>')).join('')+pick
 }).join('')
 const context=op==='send_claim'||op==='claim'?Object.values(s.tickets).filter(t=>t.next==='claim').map(t=>tag('ibox',esc(t.door+' · '+t.day)+Object.values(t.files||{}).map(id=>record.docs.find(d=>d.id===id)).filter(Boolean).map(chip).join(''))).join(''):op==='verify'?tag('ibox',esc(explainCount(s))+record.docs.filter(d=>['acceptance_act','install_hardware'].includes(d.kind)).map(chip).join('')):
 op==='resolve'?tag('ibox',esc(s.shortage?.reason)):op==='start'?tag('ibox',esc(flow.missing.length?'Не хватает документов: '+flow.missing.map(k=>flow.prep[k]).join(', '):'Документы подготовки собраны')):op==='daily'?tag('ibox','За смену · '+s.pending+' · акт до '+s.days[s.pending].due):''
 const step=flow.steps[op]||({stop:'14',resume:'14',training:'14/1',request:'14',route:'14',issue:'14/8',schedule:'14/13'})[op]
 const shortage=op==='verify'?'<details><summary>Есть расхождение</summary>'+card('shortage')+'</details>':''
 const hint=s.manual&&op==='lift'?'Приложите итоговый акт за последний рабочий день.':op==='shortage'?'Опишите расхождение. Александр получит задачу на разбор.':prompts[op]||v[2]
 return '<article class="iaction" id="step-'+op+'">'+(op==='shortage'?'':'<strong class="ipill">Нужно действие</strong><small>Шаг '+esc(step||v[0])+' · Монтаж'+(s.due?' · до '+esc(s.due):'')+'</small>')+
 '<p>'+esc(hint)+'</p>'+context+'<form data-op="'+op+'">'+fields+files+'<button class="isubmit">'+esc(s.manual?v[2]:buttons[op]||v[2])+'</button></form>'+shortage+'</article>'
}
function explainCount(s){return 'По ведомости · '+s.doors.length+' дверей · фурнитура '+(s.hardware??'—')+' шт.'}
function renderThread(){
 const s=flow.state,p=record.project
 const side=s.stop?[]:p.index===5?['defect','request','schedule','stop']:!s.started?[...(!p.paid&&!s.override?['override']:[]),'training',...(s.doors.length?['layout']:[])]:[]
 const pending=flow.sequence.filter(k=>flow.ops[k]&&(!s.manual||p.index>=4||k!=='layout'))
 const more=side.filter(k=>flow.ops[k]&&!pending.includes(k)&&!(k==='training'&&s.training))
 const lastAction=flow.feed.find(e=>e.action!=='message')?.version||0
 const log=[...flow.feed].reverse().map(e=>{
  const mine=e.actor===flow.login
  const details=Object.entries(e.data).filter(([k,v])=>k!=='doors'&&v!==''&&['number','string'].includes(typeof v)).map(([k,v])=>esc(flow.fields[k]||k)+' · '+esc(v)).join('<br>')
  const body=e.action==='message'?esc(e.data.comment):'<b>'+esc(e.title)+'</b>'+(details?'<small>'+details+'</small>':'')
  return {at:e.at,after:e.version>lastAction,html:tag('ievent'+(mine?' own':''),'<small>'+esc(e.actor)+' · '+when(e.at)+'</small>'+tag('ibubble',body))}
 })
 for(const d of record.docs)log.push({at:d.at,html:tag('ievent','<small>'+esc(record.types[d.kind]||record.prep[d.kind]||'Файл')+' · '+when(d.at)+'</small>'+chip(d))})
 const statusText=s.manual&&!s.started?[...(!p.paid&&!s.override?['Ожидается оплата или решение Жени']:[]),...flow.missing.map(k=>flow.prep[k])].join(' · ')||'Условия выхода собраны':s.stop?'Приостановлен · '+s.stop:flow.sequence.length?'Следующий шаг · '+flow.sequence.map(k=>(flow.owners[k].map(a=>flow.roles[a]).join(', ')||'Сервис')+' · '+(flow.steps[k]||k)).join(' / '):p.index===8?'Монтаж завершён':'Ожидается этап старта поставки'
 const top=bar(p.name,flow.stages[p.index-1]+' · '+(s.started&&p.index===4?'ТБ и приём объекта':'Шаг '+p.index),'/installation','<a href="#docs">Документы</a>')
 const extra=more.map(k=>'<details id="more-'+k+'"><summary>'+esc(flow.ops[k][2])+'</summary>'+card(k)+'</details>').join('')
 log.sort((a,b)=>Date.parse(a.at)-Date.parse(b.at))
 const history=log.filter(e=>!e.after).map(e=>e.html).join('')
 const replies=log.filter(e=>e.after).map(e=>e.html).join('')
 const actions=pending.map(card).join('')||tag('iempty',esc(statusText))
 $('v4').innerHTML=top+'<button class="ipin" id="pinStep">⚑　Текущий шаг</button><div id="thread">'+
 (p.demo?tag('iempty','Учебная сделка · без передачи в рабочий сервис'):'')+
 (p.count?tag('icount',esc(p.crew||'Монтаж')+' · '+p.count+' дверей'):'')+
 (s.manual&&!s.started?tag('iempty',esc(statusText)):'')+history+'<div id="current">'+actions+'</div>'+extra+replies+
 (s.handover?'<a href="#17">Гарантия и передача в сервис ›</a>':'')+
 '</div>'+(flow.ops.message?'<form id="say"><input required maxlength="500" aria-label="Сообщение по объекту" placeholder="Сообщение по объекту"><button aria-label="Отправить сообщение">↑</button></form>':'')
 const current=()=>(location.hash.startsWith('#step-')&&$(location.hash.slice(1)))||$('current')
 $('pinStep').onclick=()=>current().scrollIntoView({behavior:'smooth',block:'start'})
 document.querySelectorAll('#v4 [data-op]').forEach(f=>f.onsubmit=e=>submitStep(e,f))
 document.querySelectorAll('#v4 [data-file]').forEach(el=>el.onchange=()=>uploadStep(el))
 if($('say'))$('say').onsubmit=async e=>{
  e.preventDefault()
  const input=e.target.querySelector('input')
  if(!input.value.trim()||input.disabled)return
  input.disabled=true
  try{
   await api(url+'/flow',JSON.stringify({version:s.version,action:'message',data:{comment:input.value.trim()}}))
   await load(true)
   scrollTo(0,document.body.scrollHeight)
  }catch(err){status(err.message,true);input.disabled=false}
 }
}
async function uploadStep(el){
 const f=el.form,k=el.dataset.file,file=el.files[0]
 if(!file)return
 const op=f.dataset.op,t=flow.state.tickets[f.elements.ticket?.value]
 const day=op==='commission'?t?.day:f.elements.day?.value||flow.today
 const door=op==='commission'?t?.door:f.elements.door?.value||''
 if((op==='commission'||op==='defect')&&!door){status('Выберите дверь',true);return}
 const body=new FormData()
 body.append('file',file)
 await save('/files?'+new URLSearchParams({kind:k,day,door}),body)
}
