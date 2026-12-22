window.Discussions = (() => {
  const base = '/api/discussions';
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
    ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const time = at => new Date(at).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'});
  const day = at => new Date(at).toLocaleDateString('ru-RU',{day:'numeric',month:'short'});
  const nonce = () => [...crypto.getRandomValues(new Uint32Array(4))].join('-');
  const style = document.createElement('style');
  style.textContent = `
  .dx-step{flex:none;max-width:100%;padding:6px 12px;color:#5428af;background:white;border:0}
  .dx-pin,.dx-tabs,.dx-line{display:flex;align-items:center;gap:6px}
  .dx-pin{flex:none;background:var(--pinbg,#f6f8ff);padding-right:10px;justify-content:space-between}
  .dx-pin .turn{width:auto;flex:1;border:none}
  .dx-btn,.dx-tabs button,#dx-room button,.dx-row{border:0;font:inherit;cursor:pointer;color:#6334c7;background:#f1ebfe;border-radius:12px;padding:10px;font-weight:600}
  .dx-btn,.dx-tabs button{font-size:13px}
  .dx-tabs{margin:10px 16px;background:#f1f3f8;border-radius:14px;padding:3px}
  .dx-tabs button{flex:auto;color:#586578;background:transparent}
  .dx-tabs button[aria-pressed=true]{background:white;color:#5424be;box-shadow:0 2px 6px #17225212}
  .dx-row{display:flex;width:100%;justify-content:space-between;text-align:left;align-items:center;margin:4px 0;background:white;color:#1b2437;font-size:14px;gap:10px;padding:13px 16px}
  .dx-row span{overflow-wrap:anywhere;min-width:0}.dx-row span:last-child{text-align:right;flex:none}
  .dx-row small,#dx-room small{display:block;font-weight:400;font-size:12px;color:#64748b;margin-top:4px}
  .dx-row i{background:#6d3fd1;color:white;border-radius:20px;font:600 12px system-ui;padding:2px 7px}
  .dx-row.dx-done{color:#61736d;background:#f8faf9}.dx-event{display:grid;gap:6px;background:#f1ebfe;color:#492094;padding:14px;border-radius:16px;margin:8px 12px;overflow-wrap:anywhere}
  .dx-event button{background:white;text-align:left}.dx-file{display:block;padding:10px;border-radius:10px;background:#f3efff;color:#5428af;margin:5px 0;overflow-wrap:anywhere}
  #dx-room{box-sizing:border-box;margin:auto;padding:0;border:none;width:min(100vw,510px);height:min(92dvh,800px);max-width:100vw;max-height:100dvh;border-radius:22px;color:#182137;background:#f6f8fc;font:14px/1.45 Inter,system-ui,sans-serif;box-shadow:0 20px 80px #13245c38}
  #dx-room[open]{display:flex;flex-direction:column}#dx-room::backdrop{background:#101a3659}
  #dx-room [hidden]{display:none!important}#dx-room *{box-sizing:border-box}#dx-room .dx-head,#dx-room .dx-bottom{padding:12px;background:white;flex:none}
  #dx-room .dx-head b{flex:1;min-width:0;overflow-wrap:anywhere}
  #dx-room button{font-size:13px}#dx-room button:disabled{opacity:.5}
  #dx-room .dx-primary{background:#2457d6;color:white}
  #dx-room input:not([type=checkbox]),#dx-room textarea,#dx-room select{font:inherit;background:white;border:1px solid #dae0eb;border-radius:12px;padding:10px;width:100%;resize:none;color:inherit}
  #dx-room .dx-scroll{min-height:0;flex:1;overflow:auto;padding:14px;overscroll-behavior:contain}
  #dx-room .dx-menu{overflow:auto;max-height:45%;padding:10px;background:white;border-bottom:1px solid #dde3ef}
  #dx-room .dx-menu button,#dx-room label{display:block;width:100%;margin:6px 0;text-align:left;padding:9px}
  #dx-room .dx-bubble{width:fit-content;max-width:83%;padding:10px 13px;margin:8px 0;border-radius:16px 16px 16px 4px;white-space:pre-wrap;overflow-wrap:anywhere;background:#e7ebf2}
  #dx-room .dx-own{background:#2457d6;color:white;margin-left:auto;border-radius:16px 16px 4px 16px}
  #dx-room .dx-own small{color:#d6e5ff}#dx-room .dx-bubble small{text-align:right}
  #dx-room .dx-system{text-align:center;color:#64748b;font-size:12px;margin:12px 0}
  #dx-room .dx-error{color:#b42318;padding:0 14px;background:white}
  #dx-room .dx-bottom button{padding:9px;flex:none}#dx-room .dx-bottom textarea{min-width:0}
  #dx-room .dx-tags{max-height:112px;overflow:auto}
  #dx-room label:has(input[type=checkbox]){display:grid;grid-template-columns:auto 1fr;align-items:center;column-gap:10px}
  #dx-room label small{grid-column:2;margin:0}
  @media(max-width:560px){#dx-room{height:100dvh;border-radius:0}.dx-pin .turn{padding:9px;font-size:12px}.dx-pin .dx-btn{padding:9px;font-size:12px}
  /* Поле сообщения на всю ширину, кнопки строкой ниже; 16px — чтобы iPhone не увеличивал экран при наборе. */
  #dx-room input:not([type=checkbox]),#dx-room textarea,#dx-room select{font-size:16px}
  #dx-room .dx-bottom{padding-bottom:max(12px,env(safe-area-inset-bottom))}
  #dx-room .dx-bottom .dx-line{flex-wrap:wrap;gap:8px}
  #dx-room .dx-bottom textarea{order:-1;flex:1 0 100%}
  #dx-room .dx-bottom button{min-width:44px;min-height:44px;text-align:center}
  #dx-room .dx-bottom .dx-line .dx-primary{margin-left:auto;min-width:72px}
  #dx-room .dx-bottom>.dx-primary{width:100%;min-height:48px;font-size:15px}
  #dx-room .dx-scroll>b,#dx-room .dx-scroll>p{display:block;margin:16px 0 8px}
  #dx-room .dx-scroll>b:first-child{margin-top:0}}`;
  document.head.append(style);
  const dlg = document.createElement('dialog');
  dlg.id='dx-room';
  document.body.append(dlg);
  const find = q => dlg.querySelector(q);
  let rooms=[], tab=0, active=null, redraw, navigate, crmId, loading=false;
  const link = f => `<a class="dx-file" href="${base}/files/${f.file||f.id}">↓ ${esc(f.filename)} · v${f.version} · ${Math.ceil(f.bytes/1024)} КБ</a>`;
  const row = d => `<button type="button" class="dx-row ${d.resolved?'dx-done':''}" data-room="${d.id}"><span>${d.resolved?'✓ ':'◌ '}${esc(d.project)}<small>Шаг «${esc(d.title)}»</small></span><span><small>${day(d.updated)} · ${time(d.updated)}</small>${d.unread?`<i>${d.unread}</i>`:''}</span></button>`;
  async function api(path='', data, file) {
    const opts={cache:'no-store'};
    if(data){
      const body = new FormData();
      body.append('data',JSON.stringify(data));
      if(file) body.append('file',file);
      Object.assign(opts,{method:'POST',headers:{'X-Entryx':'discussion'},body});
    }
    const r=await fetch(base+path,opts);
    if(!r.ok){
      const e=new Error((await r.json().catch(()=>({}))).detail || 'Не удалось выполнить запрос');
      e.status=r.status; throw e;
    }
    return r.json();
  }
  async function refresh(){
    if(loading || document.hidden || (!redraw && !crmId)) return;
    loading=true;
    try{
      if(crmId) return await crm(crmId);
      const next=await api();
      if(JSON.stringify(next)!==JSON.stringify(rooms)){rooms=next;redraw();}
    }catch(e){if(e.status===403){rooms=[];redraw?.();}}
    finally{loading=false;}
  }
  async function crm(id){
    crmId=id;
    const list=document.getElementById('discussion-list'), docs=document.getElementById('discussion-docs');
    if(!list || !docs) return;
    try{
      const data=await api('?deal='+encodeURIComponent(id));
      list.innerHTML=data.map(row).join('') || 'Обсуждений пока нет';
      docs.innerHTML=data.flatMap(d=>d.files.map(f=>`<small>Из обсуждения «${esc(d.title)}» · ${esc(d.topic.slice(0,90))}</small>`+link(f))).join('');
    }catch(e){list.textContent=e.message;docs.replaceChildren();}
  }
  function begin(){
    stopRecording(active);
    active={posts:[],tags:new Set(),nonce:nonce()};
    dlg.innerHTML='<div class="dx-head dx-line"><button data-dx="close">←</button>Открываю обсуждение…</div><div class="dx-error" role="alert"></div>';
    if(!dlg.open) dlg.showModal();
    return active;
  }
  const error=e=>{if(find('.dx-error'))find('.dx-error').textContent=e.message || 'Проверьте соединение';};
  const closeBtn='<button type="button" data-dx="close" aria-label="Назад">←</button>';
  const composer=`<div class="dx-tags"></div><div class="dx-line"><button type="button" data-dx="file" aria-label="Прикрепить файл">＋</button><textarea rows="2" maxlength="10000" placeholder="Сообщение или @имя"></textarea><button type="button" data-dx="tag">@</button><button type="button" aria-label="Записать голосовое сообщение" data-dx="record">🎙</button><button class="dx-primary" data-dx="send" aria-label="Отправить">➤</button></div><input type="file" hidden><small class="dx-filename"></small>`;
  function choices(a,exclude=[]){
    return Object.entries(a.people).filter(([id])=>id!==a.me&&!exclude.includes(id)).map(([id,p])=>
      `<label><input type="checkbox" value="${esc(id)}"> ${esc(p.name)} <small>${esc(p.roles.join(', '))}</small></label>`).join('') || 'Других участников пока нет';
  }
  // Only unacknowledged sends are kept here. Scope drafts to a person and a task/room.
  function pending(a,mode,value){
    return new Promise((resolve,reject)=>{
      const req=indexedDB.open('entryx-unsent',1);
      req.onupgradeneeded=()=>req.result.createObjectStore('outgoing');
      req.onerror=()=>reject(req.error);
      req.onsuccess=()=>{
        const db=req.result,tx=db.transaction('outgoing','readwrite'),s=tx.objectStore('outgoing');
        const key=JSON.stringify([a.me,a.room?'room':'task',a.id||a.task]);
        const op=mode==='put'?s.put(value,key):s[mode](key);
        tx.oncomplete=()=>{db.close();resolve(op.result);};
        tx.onabort=()=>{db.close();reject(tx.error);};
      };
    });
  }
  const savePending=(a,entry)=>pending(a,'put',entry).catch(()=>{a.noStorage=true;});
  const clearPending=a=>pending(a,'delete').catch(()=>{});
  async function restore(a){
    const saved=await pending(a,'get').catch(()=>null);
    if(!saved||active!==a||find('textarea').value)return;
    const {data,file}=saved;
    a.nonce=data.nonce;a.tags=new Set(data.tags);a.attachment=file;
    find('textarea').value=data.text;
    if(file&&find('.dx-filename'))find('.dx-filename').textContent=file.name;
    if(!a.room){
      find('select').value=data.write?'write':'read';
      for(const el of dlg.querySelectorAll('label input'))el.checked=data.add.includes(el.value);
    }
    find('.dx-error').textContent='Восстановлено неотправленное сообщение. Проверьте и отправьте ещё раз.';
  }
  async function start(task,project){
    const a=begin();
    Object.assign(a,await api('/task/'+encodeURIComponent(task)),{task});
    if(a!==active)return;
    if(a.active)return openRoom(a.active);
    dlg.innerHTML=`<div class="dx-head dx-line">${closeBtn}<b>Новое обсуждение<small>${esc(project)} · ${esc(a.title)}</small></b></div>
      <div class="dx-scroll"><b>Что обсудить</b><textarea maxlength="10000" rows="4" placeholder="Напишите вопрос, позовите коллегу через @"></textarea><div class="dx-tags"></div>
      <p><b>Участники</b> · Вы</p><input type="search" placeholder="Поиск по имени или роли">${choices(a)}
      <p><b>Все участники сделки</b></p><select><option value="read">Могут читать</option><option value="write">Могут писать</option></select></div>
      <div class="dx-error" role="alert"></div><div class="dx-bottom"><button class="dx-primary" data-dx="send">Открыть обсуждение</button></div>`;
    await restore(a);
  }
  function bubble(a,m){
    const who=esc(m.author);
    if(m.kind==='invite'||m.kind==='resolve')return `<div class="dx-system">${who} · ${m.kind==='invite'?'Добавлен участник '+esc(m.body):'Обсуждение решено'}</div>`;
    let body=esc(m.body);
    for(const id of JSON.parse(m.mentions)){
      const name=esc(a.members[id]);
      if(name)body=body.replaceAll('@'+name,`<strong>@${name}</strong>`);
    }
    return (m.kind==='open'?`<div class="dx-system">${who} открыл обсуждение</div>`:'')+
      `<div class="dx-bubble ${m.uid===a.me?'dx-own':''}">${m.uid!==a.me?`<b>${who}</b><br>`:''}${body}${m.file?link(m):''}<small>${day(m.at)} · ${time(m.at)}</small></div>`;
  }
  function header(a){
    const d=a.room;
    find('.dx-head').innerHTML=closeBtn+`<b>${esc(d.project)}<small>Обсуждение · ${Object.keys(a.members).length} чел.</small></b>`+
      (d.resolved?'✓ Решено':d.owner===a.me?'<button data-dx="resolve">✓ Решено</button>':'')+'<button data-dx="menu" aria-label="Меню">•••</button>';
  }
  async function openRoom(id){
    const a=begin();
    a.id=id;
    Object.assign(a,await api('/'+id));
    if(active!==a)return;
    dlg.innerHTML=`<div class="dx-head dx-line"></div><button data-dx="step">Шаг «${esc(a.room.title)}»</button><div class="dx-menu" hidden></div>
      <div class="dx-scroll" role="log">${a.posts.map(m=>bubble(a,m)).join('')}</div>
      <div class="dx-error" role="alert"></div><div class="dx-bottom">${a.write?composer:'Только чтение'}</div>`;
    header(a);
    const log=find('.dx-scroll');
    log.scrollTop=log.scrollHeight;
    if(a.write)await restore(a);
    await seen(a);
  }
  async function seen(a){
    const log=find('.dx-scroll'), seq=a.posts.at(-1)?.seq;
    if(!log||!seq||a.seen===seq||document.hidden||a!==active||log.scrollHeight-log.scrollTop-log.clientHeight>40)return;
    await api('',{id:a.id,action:'seen',seq});
    a.seen=seq;
    refresh();
  }
  async function poll(){
    const a=active;
    if(!a?.room||a.busy||a.polling||document.hidden)return;
    a.polling=true;
    try{
      const d=await api('/'+a.id+'?after='+(a.posts.at(-1)?.seq||0));
      if(a!==active||a.busy)return;
      const log=find('.dx-scroll'),bottom=log.scrollHeight-log.scrollTop-log.clientHeight<50;
      if(d.write!==a.write)return await openRoom(a.id);
      a.room=d.room;a.members=d.members;a.muted=d.muted;
      if(d.posts.length){
        header(a);
        a.posts.push(...d.posts);
        log.insertAdjacentHTML('beforeend',d.posts.map(m=>bubble(a,m)).join(''));
        if(bottom||a.follow)log.scrollTop=log.scrollHeight;
        a.follow=false;
      }
      await seen(a);
    }catch(e){if(a===active){if(e.status===403)dlg.close();else error(e);}}
    finally{a.polling=false;}
  }
  function menu(a,action){
    const el=find('.dx-menu');
    const item=(k,v)=>`<button data-dx="${k}">${v}</button>`;
    if(action==='menu'&&!el.hidden){el.hidden=true;return;}
    el.hidden=false;
    if(action==='people')el.innerHTML=Object.values(a.members).map(name=>`<p>${esc(name)}</p>`).join('');
    else if(action==='files')el.innerHTML=a.posts.filter(m=>m.file).map(link).join('')||'Файлов пока нет';
    else if(action==='add')el.innerHTML='<input type="search" placeholder="Имя или роль">'+choices(a,Object.keys(a.members))+item('invite','Добавить');
    else el.innerHTML=(a.write?item('add','Добавить человека'):'')+item('people','Участники')+item('files','Файлы')+
      (a.members[a.me]&&!a.room.resolved?item('mute',a.muted?'Включить звук':'Без звука'):'');
  }
  dlg.addEventListener('input',e=>{
    const a=active,el=e.target;
    if(el.type==='search'){
      dlg.querySelectorAll('label').forEach(l=>l.hidden=!l.textContent.toLowerCase().includes(el.value.toLowerCase()));
    }
    if(el.tagName!=='TEXTAREA')return;
    if(a.retry){a.retry=false;a.nonce=nonce();}
    const match=el.value.slice(0,el.selectionStart).match(/@([^\s@]*)$/);
    find('.dx-tags').innerHTML=match?Object.entries(a.people).filter(([id,p])=>id!==a.me&&p.name.toLowerCase().includes(match[1].toLowerCase()))
      .map(([id,p])=>`<button data-dx="mention" data-uid="${esc(id)}">@${esc(p.name)}</button>`).join(' '):'';
  });
  dlg.addEventListener('change',e=>{
    if(e.target.type==='file'){active.attachment=null;find('.dx-filename').textContent=e.target.files[0]?.name||'';}
  });
  async function record(a,button){
    if(a.recorder){a.recorder.stop();return;}
    if(!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder)
      throw Error('Для микрофона нужен поддерживаемый браузер и HTTPS');
    button.disabled=true;
    let stream;
    try{
      stream=await navigator.mediaDevices.getUserMedia({audio:true});
      if(a!==active||!dlg.open){stream.getTracks().forEach(t=>t.stop());return;}
      const recorder=new MediaRecorder(stream),parts=[];
      a.recorder=recorder;
      recorder.ondataavailable=e=>parts.push(e.data);
      recorder.onstop=()=>{
        stream.getTracks().forEach(t=>t.stop());
        a.recorder=null;
        if(a!==active||!dlg.open)return;
        const ext=recorder.mimeType.includes('mp4')?'m4a':recorder.mimeType.includes('ogg')?'ogg':'webm';
        a.attachment=new File(parts,'Голосовое-'+Date.now()+'.'+ext,{type:recorder.mimeType});
        find('input[type=file]').value='';
        find('.dx-filename').textContent=a.attachment.name;
        button.textContent='🎙';
        button.setAttribute('aria-label','Записать голосовое сообщение');
      };
      recorder.start();
      button.textContent='■';
      button.setAttribute('aria-label','Остановить запись');
    } catch(e){
      stream?.getTracks().forEach(t=>t.stop());
      a.recorder=null;
      throw Error('Микрофон недоступен. Проверьте разрешение браузера.');
    }finally{button.disabled=false;}
  }
  function stopRecording(a){
    if(a?.recorder?.state==='recording')a.recorder.stop();
  }
  async function act(action,button){
    const a=active;
    if(action==='close'){dlg.close();return;}
    if(!a||a.busy)return;
    if(action==='step'){dlg.close();if(navigate)navigate(a.room);else location.assign('/app?step='+encodeURIComponent(a.room.task)+'#deal='+encodeURIComponent(a.room.deal));return;}
    if(['menu','add','people','files'].includes(action))return menu(a,action);
    if(action==='record')return record(a,button);
    if(a.recorder)throw Error('Сначала остановите запись');
    if(action==='file')return find('input[type=file]').click();
    const field=find('textarea');
    if(action==='tag'||action==='mention'){
      const uid=button.dataset.uid;
      if(uid){
        const start=field.value.lastIndexOf('@',field.selectionStart-1);
        field.setRangeText('@'+a.people[uid].name+' ',Math.max(0,start),field.selectionStart,'end');
        a.tags.add(uid);
        for(const el of dlg.querySelectorAll('label input'))if(el.value===uid)el.checked=true;
      }else field.setRangeText('@',field.selectionStart,field.selectionEnd,'end');
      field.focus();field.dispatchEvent(new Event('input',{bubbles:true}));return;
    }
    const data={action,id:a.id,sender:a.me},file=find('input[type=file]')?.files[0] || a.attachment;
    const checked=()=>Array.from(dlg.querySelectorAll('label input:checked'),el=>el.value);
    if(action==='send'){
      const text=field.value.trim();
      if(!text&&!file)throw Error('Введите сообщение');
      if(file?.size>52428800)throw Error('Максимальный размер файла 50 МБ');
      const tags=[...a.tags].filter(id=>text.includes('@'+a.people[id].name));
      const add=a.room?tags.filter(id=>!a.members[id]):checked();
      if(!a.room&&tags.some(id=>!add.includes(id)))throw Error('Уберите упоминание или добавьте участника');
      if(a.room&&add.length&&!confirm('Добавить в обсуждение '+add.map(id=>a.people[id].name).join(', ')+'?'))return;
      Object.assign(data,{action:a.room?'text':'open',task:a.task,nonce:a.nonce,text,tags,add,write:find('select')?.value==='write'});
    }
    if(action==='invite')data.add=checked();
    if(action==='mute')data.mute=!a.muted;
    if(action==='resolve'&&!confirm('Завершить обсуждение? История останется доступна.'))return;
    a.busy=true;button.disabled=true;find('.dx-error').textContent='';
    try{
      if(action==='send'){field.readOnly=true;await savePending(a,{data,file});}
      const result=await api('',data,action==='send'?file:null);
      if(action==='send')await clearPending(a);
      if(a!==active)return;
      if(data.action!=='text')return await openRoom(result.id);
      field.value='';find('input[type=file]').value='';find('.dx-filename').textContent='';
      a.attachment=null;a.retry=false;a.tags.clear();a.nonce=nonce();a.follow=true;field.focus();
    }catch(e){
      if(action==='send' && e.status && e.status<500)await clearPending(a);
      if(e instanceof TypeError && action==='send'){
        a.retry=true;
        throw Error(a.noStorage?'Нет связи. Оставьте окно открытым для повтора.':'Нет связи. Сообщение сохранено, повторим при подключении.');
      }
      throw e;
    }finally{if(field)field.readOnly=false;button.disabled=false;a.busy=false;refresh();}
    await poll();
  }
  dlg.addEventListener('close',()=>{stopRecording(active);active=null;refresh();});
  window.addEventListener('pagehide',()=>stopRecording(active));
  dlg.addEventListener('keydown',e=>{
    if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&e.target.tagName==='TEXTAREA'&&active?.room){
      e.preventDefault();find('[data-dx=send]').click();
    }
  });
  document.addEventListener('click',e=>{
    const b=e.target.closest('[data-dx],[data-room],[data-dx-task],[data-dx-tab]');
    if(!b)return;
    e.stopPropagation();e.preventDefault();
    const d=b.dataset;
    if(d.dxTab!==undefined){tab=+d.dxTab;redraw();return;}
    (d.room?openRoom(d.room):d.dxTask?start(d.dxTask,d.project):act(d.dx,b)).catch(error);
  },true);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden){poll();refresh();}});
  window.addEventListener('online',()=>{
    if(active?.retry&&!active.busy)find('[data-dx=send]')?.click();
    else poll();
    refresh();
  });
  setInterval(poll,2200);
  setInterval(refresh,9000);
  return {
    crm,
    init(draw,go){redraw=draw;navigate=go;refresh();},
    count:()=>rooms.reduce((n,r)=>n+Number(r.alerts),0),
    pin(t,p){
      if(!t)return '';
      const d=rooms.find(r=>!r.resolved&&r.deal===p.id&&(r.task===t.id||r.step===t.step_id));
      return `<button class="dx-btn" ${d?'data-room="'+d.id+'"':'data-dx-task="'+esc(t.id)+'" data-project="'+esc(p.name)+'"'}>${d?'Обсуждение · '+d.unread:'Открыть обсуждение'}</button>`;
    },
    tabs:()=>`<div class="dx-tabs">${['Все','Обсуждения','Лента ЖК'].map((v,i)=>`<button data-dx-tab="${i}" aria-pressed="${tab===i}">${v}</button>`).join('')}</div>`,
    get tab(){return tab;},
    list:()=>rooms.length?'<div class="cap">Обсуждения</div>'+rooms.map(row).join(''):tab===1?'<div class="cap">Обсуждений пока нет</div>':'',
    events:p=>rooms.filter(d=>d.deal===p.id).flatMap(d=>[{at:d.opened,dx:d},...(d.resolved?[{at:d.resolved,dx:d,done:true}]:[])]),
    card:({dx:d,done})=>`<div class="dx-event"><small>Entryx AI · обсуждение</small><b>${done?esc(d.resolver)+' · Обсуждение решено':esc(d.creator)+' открыл обсуждение'}</b>${esc(d.title)} · ${esc(d.topic.slice(0,150))}<button class="dx-btn" data-room="${d.id}">Зайти в обсуждение →</button></div>`
  };
})();
