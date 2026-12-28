// Desktop agent. Keep the prototype styles isolated from the CRM layout.
(() => {
  const host = document.createElement('entryx-agent');
  document.body.append(host);
  const ui = host.attachShadow({mode:'open'});
  ui.innerHTML = `<style>

:host{--ink:#16181D;--mut:#5F6368;--faint:#8A8F98;--line:#EDEDEA;--line2:#DADCE0;--blue:#2457D6;--blue-s:#EAF0FD;--red:#B42318;--red-s:#FDECEC;--or:#C2410C;--gr:#15803D;--board:#F3F3F1;--card:#F4F4F2}
*{box-sizing:border-box}
.agentbar{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);width:min(720px,58vw);z-index:20;padding:6px;border-radius:34px;background:rgba(36,87,214,.10);box-shadow:0 10px 40px rgba(36,87,214,.18);transition:opacity .2s,transform .2s}
.agentbar .in{height:56px;border-radius:28px;background:#fff;border:1px solid #CFD9F6;display:flex;align-items:center;gap:12px;padding:0 8px 0 10px;cursor:text}
.ava{width:40px;height:40px;border-radius:20px;background:var(--blue);color:#fff;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:16px;flex-shrink:0;position:relative}
.ava:after{content:"";position:absolute;right:-1px;bottom:-1px;width:11px;height:11px;border-radius:6px;background:#22C55E;border:2px solid #fff}
.ctx{height:28px;padding:0 10px;border-radius:14px;background:var(--blue-s);color:var(--blue);font-size:13px;font-weight:600;display:flex;align-items:center;gap:6px;white-space:nowrap}
.ph{flex:1;position:relative;height:24px;overflow:hidden;font-size:15.5px;color:var(--faint)}
.ph span{position:absolute;inset:0;transition:transform .45s,opacity .45s;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ph span.out{transform:translateY(-100%);opacity:0}
.ph span.wait{transform:translateY(100%);opacity:0}
.kbd{font-size:12px;color:var(--faint);border:1px solid var(--line2);border-radius:6px;padding:2px 6px}
.ibtn{width:40px;height:40px;border-radius:20px;border:none;background:var(--ink);display:flex;align-items:center;justify-content:center;flex-shrink:0}
.agentbar.hide{opacity:0;transform:translateX(-50%) translateY(20px);pointer-events:none}

/* ---------- агент: раскрытое окно ---------- */
.scrim{position:fixed;inset:0;background:rgba(22,24,29,.18);opacity:0;pointer-events:none;transition:opacity .2s;z-index:21}
.panel{position:fixed;left:50%;bottom:24px;width:min(1040px,72vw);height:min(640px,calc(100vh - 110px));transform:translateX(-50%) translateY(24px) scale(.96);opacity:0;pointer-events:none;transition:all .25s cubic-bezier(.2,.8,.2,1);z-index:22;background:#fff;border-radius:24px;box-shadow:0 24px 80px rgba(16,24,40,.28),0 0 0 6px rgba(36,87,214,.10);display:flex;flex-direction:column;overflow:hidden}
.open .scrim{opacity:1;pointer-events:auto}
.open .panel{opacity:1;pointer-events:auto;transform:translateX(-50%) translateY(0) scale(1)}
.ptop{display:flex;align-items:center;gap:12px;padding:14px 18px 12px 18px;border-bottom:1px solid var(--line)}
.ptop .name{display:flex;flex-direction:column}
.ptop .name b{font-size:15.5px}.ptop .name s{text-decoration:none;font-size:12.5px;color:var(--mut)}
.ptop .act{margin-left:auto;display:flex;gap:6px}
.ptop .act button{width:34px;height:34px;border-radius:10px;border:none;background:transparent;display:flex;align-items:center;justify-content:center;color:var(--mut)}
.ptop .act button:hover{background:#F4F4F2}
.pbody{flex:1;overflow:auto;padding:18px 22px 8px}
.pfoot{padding:10px 18px 16px;display:flex;flex-direction:column;gap:10px}
.pchips{display:flex;gap:8px;flex-wrap:wrap}
.pchips a{height:34px;padding:0 14px;border-radius:17px;border:1px solid var(--line2);font-size:14px;font-weight:500;display:flex;align-items:center;gap:6px;white-space:nowrap}
.pchips a.acc{border-color:var(--blue);background:var(--blue-s);color:var(--blue);font-weight:600}
.pinput{height:52px;border-radius:26px;border:1.5px solid var(--blue);display:flex;align-items:center;gap:10px;padding:0 8px 0 18px;box-shadow:0 0 0 4px rgba(36,87,214,.10)}
.pinput input{flex:1;border:none;outline:none;font:inherit;font-size:15.5px;color:var(--ink)}
.pinput input::placeholder{color:var(--faint)}

/* сегодня */
.today{display:grid;grid-template-columns:1.25fr 1fr;gap:28px}
.thead{display:flex;align-items:flex-end;justify-content:space-between;margin-bottom:14px}
.thead s{text-decoration:none;font-size:13.5px;color:var(--mut)}
.thead h2{margin:2px 0 0;font-size:28px;letter-spacing:-.02em}
.plus{height:38px;padding:0 14px;border-radius:19px;border:none;background:var(--ink);color:#fff;font-size:14px;font-weight:600;display:flex;align-items:center;gap:6px}
.task{display:flex;align-items:center;gap:12px;padding:13px 16px;border-radius:14px;background:var(--card);margin-bottom:8px;cursor:pointer}
.task:hover{background:#EDEDE9}
.dot{width:8px;height:8px;border-radius:4px;flex-shrink:0}
.project-mark{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:5px}
.task .tx{flex:1}.task .tx s{text-decoration:none;display:block;font-size:12.5px;color:var(--mut)}.task .tx b{font-size:15px}
.sec{font-size:12.5px;font-weight:600;color:var(--mut);text-transform:uppercase;letter-spacing:.06em;margin:4px 0 8px}
.proj{display:flex;align-items:center;gap:12px;padding:9px 6px;border-radius:12px;cursor:pointer}
.proj:hover{background:#F7F7F5}
.proj i{width:38px;height:38px;border-radius:11px;background:var(--ink);color:#fff;font-style:normal;font-weight:600;display:flex;align-items:center;justify-content:center}
.proj .tx{flex:1}.proj .tx b{display:block;font-size:15px}.proj .tx s{text-decoration:none;font-size:13px;color:var(--mut)}
.cnt{min-width:22px;height:22px;border-radius:11px;background:var(--blue);color:#fff;font-size:12px;font-weight:600;display:flex;align-items:center;justify-content:center;padding:0 6px}

/* сделка в агенте */
.dpan{display:grid;grid-template-columns:1.1fr 1fr;gap:24px}
.now{border:1px solid #F3C4C0;border-radius:16px;overflow:hidden}
.now .h{background:var(--red-s);padding:12px 16px;font-size:13px;font-weight:600;color:var(--red);display:flex;justify-content:space-between}
.now .b{padding:14px 16px;display:flex;flex-direction:column;gap:12px}
.now h3{margin:0;font-size:19px}
.why{font-size:14px;line-height:1.5;color:var(--ink)}
.btns{display:flex;gap:8px;flex-wrap:wrap}
.btn{height:40px;padding:0 14px;border-radius:10px;border:1px solid var(--line2);background:#fff;font-size:14px;font-weight:500;display:flex;align-items:center;gap:6px}
.btn.p{background:var(--blue);border-color:var(--blue);color:#fff;font-weight:600}
.chk{display:flex;flex-direction:column;gap:0}
.chk div{display:flex;align-items:center;gap:10px;padding:9px 0;border-top:1px solid var(--line);font-size:14px}
.chk em{font-style:normal;margin-left:auto;font-size:12.5px;color:var(--mut)}
.ok{width:18px;height:18px;border-radius:9px;background:var(--gr);color:#fff;font-size:11px;display:flex;align-items:center;justify-content:center}
.no{width:18px;height:18px;border-radius:9px;border:1.5px solid var(--faint)}
.lk{width:18px;height:18px;border-radius:9px;background:var(--red);color:#fff;font-size:10px;display:flex;align-items:center;justify-content:center}
.feed{display:flex;flex-direction:column;gap:10px}
.msg{font-size:14px;line-height:1.45}
.msg .who{display:flex;align-items:center;gap:8px;font-size:12.5px;color:var(--mut);margin-bottom:3px}
.msg .who i{width:22px;height:22px;border-radius:11px;color:#fff;font-style:normal;font-size:11px;font-weight:600;display:flex;align-items:center;justify-content:center}
.bub{padding:10px 12px;border-radius:4px 14px 14px 14px;background:var(--card)}
.bub.bot{background:var(--blue-s)}
.sys{font-size:12.5px;color:var(--faint);padding-left:30px}


:host{font:15px/1.4 Inter,system-ui,sans-serif;color:var(--ink);position:relative;z-index:90}
button,a{font:inherit;cursor:pointer;color:inherit;text-decoration:none}
button{border:0;background:none;padding:0}
.ctx{display:block;max-width:35%;line-height:28px;overflow:hidden;text-overflow:ellipsis}
.ph,.name,.tx,.today>div,.dpan>div,.pinput input,.pbody{min-width:0;min-height:0}
.name s{display:block;white-space:nowrap;text-overflow:ellipsis;overflow:hidden}
.pbody{overflow-wrap:anywhere;overscroll-behavior:contain}
.pchips{flex-wrap:nowrap;overflow:auto;padding-bottom:2px}
.pchips a:focus-visible{outline-offset:-2px}
.task,.proj{width:100%;text-align:left}
.panel.full{width:calc(100vw - 32px);height:calc(100dvh - 32px);bottom:16px}
.now.ok{border-color:#cfd9f6}.now.ok .h{color:var(--blue);background:var(--blue-s)}
.now .h{gap:10px}.now .h b,.cnt,.proj i{flex:none}
.chk div{gap:8px}.chk em{margin-left:auto}
.bub{white-space:pre-wrap}.reply{margin:14px 0;display:grid;gap:7px}
.reply .bub:not(.bot){margin-left:12%}.reply .bub.bot{margin-right:10%}
.pinput .ibtn{background:var(--blue)}
.panel.phone{width:min(520px,94vw);height:min(840px,calc(100dvh - 40px))}.phone .pfoot{display:none}.phone .pbody{padding:0;overflow:hidden;display:flex}.pbody iframe{flex:1;width:100%;max-width:520px;margin:0 auto;border:0}
@media(max-width:1279px){
 .panel,.agentbar{width:calc(100vw - 32px);bottom:16px}
 .panel{height:min(740px,calc(100dvh - 32px))}
 .today,.dpan{grid-template-columns:minmax(0,1fr)}
}
@media(max-width:600px){
 .kbd{display:none}.pbody,.pfoot,.ptop{padding:12px}.agentbar .in{gap:6px}
 .pinput input{font-size:16px}.ptop{gap:6px}.ctx{max-width:30%}
}
</style><div id="agent"><div class="agentbar" id="bar">
    <div class="in" role="button" tabindex="0" aria-label="Агент Entryx" data-open>
      <div class="ava">E</div>
      <span class="ctx" id="ctx" style="display:none"></span>
      <div class="ph" id="ph"></div>
      <span class="kbd">⌘ J</span>
      <button class="ibtn" aria-label="Голос"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg></button>
    </div>
  </div>
  <div class="scrim" data-close></div>
  <div class="panel" id="panel" role="dialog" aria-modal="true" aria-label="Агент Entryx" inert>
    <div class="ptop">
      <div class="ava">E</div>
      <div class="name"><b>Агент Entryx</b><s id="pctx">по всем вашим сделкам</s></div>
      <div class="act">
        <button title="Открыть на весь экран"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/></svg></button>
        <button data-close title="Свернуть"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg></button>
      </div>
    </div>
    <div class="pbody" id="pbody"></div>
    <div class="pfoot">
      <div class="pchips" id="pchips"></div>
      <div class="pinput"><input id="pin" autocomplete="off" aria-label="Вопрос агенту" placeholder=""><button class="ibtn" aria-label="Отправить"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M5 12l7-7 7 7"/></svg></button></div>
      <div id="message-draft" class="sys" hidden>Вы не отправили это сообщение</div>
    </div>
  </div>
</div>`;
  const el = s => ui.querySelector(s);
  const panel=el('#panel'), input=el('#pin'), bar=el('#bar'), body=el('#pbody');
  const current=()=>serviceMode?null:deal;
  const stageName=d=>stage(d.stage)?.label||d.stage;
  const openTasks=d=>d.steps.filter(t=>!t.done);
  const primary=d=>openTasks(d).find(t=>t.blocking)||openTasks(d)[0];
  const btn=(action,label,cls='btn')=>`<button class="${cls}" data-do="${action}">${esc(label)}</button>`;
  const local=(key,fallback='')=>{try{return localStorage.getItem(key)||fallback}catch{return fallback}};
  let hints=[],index=0,context='',mobile,agent,login,history=[],pending=false,notice='',speech,revision=0;
  let draftDeal;
  const messageKey = deal => login && deal ? 'entryx.message.' + encodeURIComponent(login) + ':' + encodeURIComponent(deal) : '';
  const draftHint = () => { el('#message-draft').hidden = !draftDeal || !input.value; };
  const restoreMessage = () => { input.value = local(messageKey(draftDeal)); draftHint(); };
  function saveMessage(){
    const key=messageKey(draftDeal);
    if(key)try{if(input.value)localStorage.setItem(key,input.value);else localStorage.removeItem(key)}catch{}
    draftHint();
  }
  input.addEventListener('input',saveMessage);
  const isOpen=()=>!panel.inert;
  function rotate(reset=false){
    if(!hints.length)return;
    index=reset?0:(index+1)%hints.length;
    const ph=el('#ph'), next=document.createElement('span');
    next.textContent=input.placeholder=hints[index];
    next.className='wait';
    for(const old of ph.children){old.className='out';setTimeout(()=>old.remove(),480)}
    ph.append(next);
    requestAnimationFrame(()=>requestAnimationFrame(()=>next.className=''));
  }
  function sync(){
    const d=current(),t=d&&primary(d);
    if(draftDeal!==d?.id){draftDeal=d?.id;restoreMessage();}
    const key=JSON.stringify([route,d?.id,d?.stage,d?.person,d?.late,t?.id,d?.name]);
    if(context===key)return;
    context=key;
    el('#ctx').textContent=d?.name||'';
    el('#ctx').style.display=d?'block':'none';
    el('#pctx').textContent=d?d.name+' · этап «'+stageName(d)+'»':serviceMode?'по сервисным заявкам':'по всем вашим сделкам';
    hints=d?['Спросите что угодно про '+d.name,slow(d)&&'Почему сделка тормозит?',
      t?.files.length&&'Загрузи '+(db.types[t.files[0]]||t.files[0]),t?.sign&&'Что ждёт моей подписи?',
      d.person&&'Напомнить @'+d.person+': '+(t?.title||d.action),'Что нужно, чтобы перейти дальше?', 'Кто участники сделки?']
      :serviceMode?['Какие заявки просрочены?','Какие заявки на мне?','Что горит сегодня?']:
      ['Спросите: что горит сегодня?','Новая сделка: «ЖК Highvill, BI Group, 300 дверей»','Какие сделки тормозят и почему?','Что ждёт моей подписи?','Сколько денег придёт до конца месяца?','Покажи сделки Гульбану на сверке'];
    hints=hints.filter(Boolean);
    rotate(true);
    if(isOpen())close();
  }
  window.crmAgentRefresh=sync;
  setInterval(()=>{if(!document.hidden)rotate()},3000);
  function unread(p){
    try{
      const g=JSON.parse(local('entryx.read.'+encodeURIComponent(login||'local')+'.'+agent,'{}')).g;
      return g?p.feed.filter(e=>e.id>(g[p.id]||0)).length:0;
    }catch{return 0}
  }
  function data(){
    if(serviceMode){
      const rows=(svc?.rows||[]).filter(r=>r.stage!=='closed'&&r.mine);
      return {tasks:rows.map(r=>({deal:r.name,title:r.action,hot:r.late>0,deal_id:r.id})),
        projects:rows.map(r=>({name:r.name,id:r.id,turn:r.action}))};
    }
    const tasks=[...(mobile?.tasks||[])];
    for(const e of mobile?.errands||[])if(!e.mine&&e.open&&e.kind!=='mention')
      tasks.push({deal:e.deal||e.from,title:e.text,errand:e.id,due:e.due});
    const projects=(mobile?.projects||[]).filter(p=>!p.closed||tasks.some(t=>t.deal_id===p.id));
    return {tasks,projects};
  }
  const projectColor=value=>/^#[0-9a-f]{6}$/i.test(value)?value:'var(--ink)';
  function dashboard(){
    const {tasks,projects}=data();
    const hot=t=>Boolean(t.hot);
    const href=t=>t.errand?'/app?agent='+encodeURIComponent(agent)+'#today':(serviceMode?'/service#':'#deal/')+encodeURIComponent(t.deal_id);
    const list=tasks.sort((a,b)=>Number(hot(b))-Number(hot(a))).map(t=>{
      const color=hot(t)?'#D92D20':'var(--blue)';
      return `<a class="task" href="${href(t)}"><span class="dot" style="${t.draft&&!hot(t)?'border:1px solid var(--faint)':'background:'+color}"></span><div class="tx"><s>${t.color?`<i class="project-mark" style="background:${projectColor(t.color)}"></i>`:''}${esc(t.deal)} · ${esc(t.due||(hot(t)?'Просрочено':'в работе'))}</s><b>${esc(t.title)}</b></div>›</a>`;
    }).join('');
    const right=projects.map(p=>{
      const count=unread(p);
      const style=`style="background:${projectColor(p.color)}"`;
      return `<a class="proj" href="${href({deal_id:p.id})}"><i ${style}>${esc(p.letter||p.name[0])}</i><div class="tx"><b>${esc(p.name)}</b><s>${esc(p.feed?.at(-1)?.title||p.events?.at(-1)?.text||p.turn||p.stage)}</s></div>${count?`<span class="cnt">${count}</span>`:''}</a>`;
    }).join('');
    return `<div class="today"><div><div class="thead"><div><s>${new Date().toLocaleDateString('ru',{weekday:'long',day:'numeric',month:'long'})} · ${counted(tasks.length,'дело','дела','дел')}</s><h2>Сегодня</h2></div>${!serviceMode&&db?.create?btn('new','＋ Сделка','btn p'):''}</div>${list||esc(notice||'На сегодня всё')}</div><div><div class="sec">${serviceMode?'Мои заявки':'Мои проекты'}</div>${right||esc(notice||'Нет активных проектов')}</div></div>`;
  }
  function detail(d){
    const t=primary(d),mine=openTasks(d).filter(x=>x.mine);
    const sign=mine.some(x=>x.options.some(o=>o.sign)),file=mine.some(x=>x.files.length);
    const controls=[sign&&btn('sign','Подписать ЭЦП','btn p'),t&&btn('step','К задаче',sign?'btn':'btn p'),
      t&&d.person&&btn('remind','Напомнить @'+d.person),file&&btn('file','Загрузить файл')];
    const checks=d.steps.map(x=>`<div><span style="color:var(--${x.done?'gr':'blue'})">${x.done?'✓':'○'}</span>${esc(x.title)}<em>${esc(x.person)}</em></div>`).join('');
    const events=[...d.events,...d.docs.map(f=>({at:f.at,text:f.name||f.filename,kind:'file'}))]
      .sort((a,b)=>String(b.at).localeCompare(String(a.at))).map(e=>{
        const when=date(e.at),bot=e.kind==='group';
        if(!bot&&e.kind!=='crm')return `<div class="sys">${esc(e.text)} · ${esc(when)}</div>`;
        return `<div class="msg"><div class="who">${bot?'Агент':'CRM'} · ${esc(when)}</div><div class="bub ${bot?'bot':''}">${esc(e.text)}</div></div>`;
      }).join('');
    return `<div class="dpan"><div><div class="now ${slow(d)?'':'ok'}"><div class="h">Сейчас по сделке · ${esc(stageName(d))}${slow(d)?'<b>+'+counted(d.late,'день','дня','дней')+'</b>':''}</div><div class="b"><h3>${esc(t?.title||d.action||'Нет открытых задач')}</h3><div class="why">${esc([d.person&&'На ком — '+d.person,d.held||d.action].filter(Boolean).join('. '))}</div><div class="btns">${controls.filter(Boolean).join('')}</div><div class="chk">${checks}${d.held?'<div>🔒 '+esc(d.held)+'</div>':''}</div></div></div></div><div class="feed"><div class="sec">Лента сделки</div>${events||'Событий пока нет'}</div></div>`;
  }

  const storageKey=()=> 'entryx.crm.thread.'+login;
  function save(){
    if(login)try{sessionStorage.setItem(storageKey(),JSON.stringify(history.slice(-40)))}catch{}
  }
  function render(scroll=false){
    const d=current();
    const chips=d?[slow(d)&&'Почему тормозит?','Что дальше?','Документы сделки','Написать в ленту','Кто участники']:
      serviceMode?['Что горит?','Мои заявки']: [db?.create&&'＋ Сделка','Что горит?','Что на этой неделе','Ждут моей подписи','Тормозят'];
    el('#pchips').innerHTML=chips.filter(Boolean).map(q=>`<a href="#" class="${q.startsWith('＋')?'acc':''}" data-query="${esc(q)}">${esc(q)}</a>`).join('');
    // На карточке сделки показываем тот же чат, что в телефоне: задачи с полями, файлы и модель.
    const chat=d&&!serviceMode&&agent?'/app?agent='+encodeURIComponent(agent)+'#deal='+encodeURIComponent(d.id):'';
    panel.classList.toggle('phone',!!chat);
    if(chat){
      if(body.querySelector('iframe')?.getAttribute('src')!==chat)body.innerHTML=`<iframe src="${esc(chat)}" title="Чат сделки" allow="microphone; web-share; clipboard-write"></iframe>`;
      return;
    }
    const top=body.scrollTop;
    body.innerHTML=(d?detail(d):dashboard())+history.map(h=>`<div class="reply"><div class="sec">${esc(h.context)}</div><div class="bub">${esc(h.q)}</div><div class="bub bot">${esc(h.text)}</div>${h.action&&h.key===context?btn(h.action,h.label,'btn p'):''}</div>`).join('');
    body.scrollTop=scroll?body.scrollHeight:top;
  }
  window.addEventListener('storage',e=>{if(e.key==='entryx.session.changed')location.replace('/app#home');});
  window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
  const identity=api('/api/whoami').then(w=>{
    login=w.login;
    if(!input.value)restoreMessage();
    if(w.switched){
      const link=document.createElement('a');
      link.href='/app#home';
      link.textContent=w.name+' · В профиль';
      link.title='Откройте профиль для возврата в админку';
      link.style.cssText='position:fixed;bottom:8px;left:12px;background:#eef3ff;color:#2457d6;padding:5px 10px;border-radius:12px;z-index:30;font-size:12px';
      document.body.append(link);
    }
    if(login)try{history=JSON.parse(sessionStorage.getItem(storageKey())||'[]')}catch{}
  }).catch(()=>{});
  async function open(){
    if(isOpen()||document.querySelector('dialog[open]'))return;
    sync();
    const rev=++revision;
    const d=current();
    panel.inert=false;bar.inert=true;bar.classList.add('hide');el('#agent').classList.add('open');
    notice='Загрузка…';
    body.scrollTop=0;
    render();input.focus({preventScroll:true});
    await identity;
    if(rev!==revision)return;
    try{
      if(!serviceMode){
        agent=null;mobile=null;
        const roles=(await api('/api/agents')).filter(r=>!r.section||r.section==='core');
        if(rev!==revision)return;
        const want=d?.agent||local('entryx.agent','manager');
        const role=roles.find(r=>r.key===want)||roles[0];
        if(!role)throw Error('Нет доступной роли');
        agent=role.key;
        if(!d){
          const me=await api('/api/me?agent='+encodeURIComponent(agent));
          if(rev!==revision)return;
          mobile=me;
        }
      }
      notice='';
    }catch(e){if(rev===revision)notice=e.message}
    if(rev===revision)render();
  }
  function close(){
    revision++;speech?.abort();panel.inert=true;bar.inert=false;
    el('#agent').classList.remove('open');bar.classList.remove('hide');panel.classList.remove('full');
    if(panel.classList.contains('phone')){body.innerHTML='';panel.classList.remove('phone')}
    // Задачу могли выполнить прямо в чате — карточка CRM перечитывает сделку.
    if(current()&&!serviceMode)load(false);
    el('[data-open]').focus({preventScroll:true});
  }
  function describe(block){
    if(!block)return '';
    if(typeof block==='string')return block;
    const rows=block.rows||block.items||block.files||[];
    if(block.t==='chips')return '';
    return [block.title,block.name,block.text,block.meta,block.turn,block.value,
      ...(block.facts||[]).map(f=>f.join(' — ')),...(Array.isArray(rows)?rows.map(describe):[])].filter(Boolean).join('\n');
  }
  async function ask(query, fromInput=false){
    const q=query.trim();if(!q||pending)return;
    const started=context;
    const draftKey=fromInput?messageKey(draftDeal):'';
    pending=true;
    if(fromInput){input.value='';draftHint();}
    await identity;
    if(started!==context){pending=false;input.value=q;return}
    const d=current(),{tasks}=data();
    const h={key:context,context:el('#pctx').textContent,q,text:'Ищу…'};
    history.push(h);render(true);
    const suggest=(action,label,text)=>Object.assign(h,{action,label,text});
    try{
      if(!serviceMode&&db?.create&&/новая сделка|созда.*сделк|＋ сделка/i.test(q))
        suggest('new','＋ Сделка','Проверьте данные в форме создания сделки.');
      else if(d&&/напом/i.test(q)&&primary(d))suggest('remind','Напомнить @'+d.person,'Напоминание появится в ленте сделки.');
      else if(d&&/написать в ленту|отправ/i.test(q))suggest('feed','Перейти к сообщению','Введите и подтвердите сообщение в ленте.');
      else if(d&&/загруз|прикреп/i.test(q)&&openTasks(d).some(t=>t.mine&&t.files.length))suggest('file','Загрузить файл','Выберите файл для открытого шага.');
      else if(d&&/подпис/i.test(q)&&openTasks(d).some(t=>t.mine&&t.options.some(o=>o.sign)))suggest('sign','Подписать ЭЦП','Проверьте документы и подтвердите подпись.');
      else if(d&&/документ|файл/i.test(q))h.text=d.docs.map(f=>f.name||f.filename||db.types[f.kind]||f.kind).join('\n')||'Документов пока нет';
      else if(d&&/участник|кто в сделке/i.test(q))h.text=Object.entries(d.people).map(([role,p])=>[p.name,db.roles[role]?.name].filter(Boolean).join(' · ')).join('\n')||d.person||'Участники не указаны';
      else if(d&&/тормоз|дальше|перейти|на ком|этап/i.test(q))
        suggest('step','Открыть этап',[stageName(d),d.person,d.held,...openTasks(d).map(t=>t.title)].filter(Boolean).join('\n'));
      else if(!d&&(/горит|тормоз|просроч/i.test(q)||serviceMode)){
        const all=serviceMode?svc.rows:db.items;
        const rows=serviceMode&&!/горит|тормоз|просроч/i.test(q)?tasks.map(t=>t.deal+' — '+t.title):
          all.filter(slow).map(r=>r.name+' · +'+r.late+' дн. — '+(r.held||r.action||r.person||''));
        h.text=rows.join('\n')||'Нет подходящих дел.';
      }else if(!d&&/подпис/i.test(q))h.text=tasks.filter(t=>/подпис|эцп/i.test(t.title)).map(t=>t.deal+' — '+t.title).join('\n')||'Нет задач на подпись.';
      else{
        if(!agent)throw Error(notice||'Дождитесь загрузки роли');
        const reply=await api('/api/crm-agent/query',{agent,query:q,deal_id:d?.id||''});
        h.text=reply.blocks.map(describe).filter(Boolean).join('\n')||'Уточните вопрос о задаче, сроке, документе или сделке.';
      }
      if(draftKey && local(draftKey).trim()===q)try{localStorage.removeItem(draftKey)}catch{}
    }catch(e){
      h.text=e.message;
      if(draftKey && draftKey===messageKey(draftDeal) && !input.value)restoreMessage();
    }
    finally{pending=false;save();if(isOpen())render(true)}
  }
  async function act(action){
    const d=current();
    close();
    if(action==='new'&&db?.create)return window.crmNewDeal();
    if(!d)return;
    if(action==='feed')return focusFeed();
    if(action==='remind'){
      if(!confirm('Добавить напоминание в ленту «'+d.name+'»? Кому: '+d.person))return;
      await write(d,'remind');toast('Напоминание добавлено в ленту');if(current()===d)await load(false);return;
    }
    const t=action==='step'?primary(d):openTasks(d).find(x=>x.mine&&(action==='sign'?x.options.some(o=>o.sign):x.files.length));
    const box=document.getElementById('task'+d.steps.indexOf(t))||document.getElementById('steps');
    if(!box)return toast('Откройте актуальную задачу в CRM');
    box.scrollIntoView({block:'center'});
    if(action==='file'){
      const files=box.querySelectorAll('input[data-kind]');
      if(files.length===1)files[0].click();
      else toast('Выберите нужное поле документа в задаче');
    }
    if(action==='sign'){
      const k=t.options.findIndex(o=>o.sign);
      box.querySelector('[data-action="answer"][data-key="'+k+'"]')?.click();
    }
  }
  function dictate(){
    const Speech=window.SpeechRecognition||window.webkitSpeechRecognition;
    if(!Speech){input.placeholder='Диктовка недоступна в этом браузере';return}
    speech=new Speech();speech.lang='ru-RU';
    speech.onresult=e=>{input.value=e.results[0][0].transcript;saveMessage();input.focus()};
    speech.onerror=()=>{if(isOpen())input.placeholder='Проверьте доступ к микрофону'};
    speech.start();
  }
  ui.addEventListener('click',e=>{
    const hit=s=>e.target.closest(s);
    if(hit('[data-open]')){open();if(hit('.ibtn'))dictate();return}
    if(hit('[data-close]'))return close();
    if(hit('.act button')){panel.classList.toggle('full');return}
    if(hit('[data-do]'))return act(hit('[data-do]').dataset.do).catch(e=>toast(e.message));
    if(hit('[data-query]')){
      e.preventDefault();const q=hit('[data-query]').dataset.query;
      if(q==='＋ Сделка')return act('new');
      if(q==='Написать в ленту')return act('feed');
      return ask(q);
    }
    if(hit('.pinput button'))return ask(input.value,true);
    if(hit('a'))close();
  });
  window.addEventListener('keydown',e=>{
    if((e.ctrlKey||e.metaKey)&&(e.code==='KeyJ'||e.key.toLowerCase()==='j')){e.preventDefault();isOpen()?close():open();return}
    if(!isOpen()){
      if(ui.activeElement===el('[data-open]')&&['Enter',' '].includes(e.key)){e.preventDefault();open()}
      return;
    }
    if(e.key==='Escape'){e.preventDefault();e.stopPropagation();close()}
    if(e.key==='Enter'&&ui.activeElement===input&&!e.isComposing){e.preventDefault();ask(input.value,true)}
    if(e.key==='Tab'){
      const first=el('.act button'),last=el('.pinput button');
      if(e.shiftKey&&ui.activeElement===first){e.preventDefault();last.focus()}
      else if(!e.shiftKey&&ui.activeElement===last){e.preventDefault();first.focus()}
    }
  },true);
  window.addEventListener('hashchange',()=>{if(isOpen())close()});
  sync();
})();
