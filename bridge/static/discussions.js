window.Discussions = (() => {
  const base = '/api/discussions';
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
    ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const time = at => new Date(at).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'});
  const day = at => new Date(at).toLocaleDateString('ru-RU',{day:'numeric',month:'short'});
  const nonce = () => [...crypto.getRandomValues(new Uint32Array(4))].join('-');
  const icon = {
    back: '<svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><path d="M15 6l-6 6 6 6"/></svg>',
    check: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><path d="M5 12l5 5 9-10"/></svg>',
    menu: '<svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><circle cx="12" cy="5" r="1.200"/><circle cx="12" cy="12" r="1.200"/><circle cx="12" cy="19" r="1.200"/></svg>',
    pin: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><path d="M9 4h6M10 4l-.5 6L7 13h10l-2.5-3L14 4M12 13v7"/></svg>',
    arrow: '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><path d="M9 6l6 6-6 6"/></svg>',
    doc: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/></svg>',
    plus: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><path d="M12 5v14M5 12h14"/></svg>',
    mic: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3M9 21h6"/></svg>',
    send: '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><path d="M12 19V5M6 11l6-6 6 6"/></svg>',
    add: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><circle cx="10" cy="8" r="3.500"/><path d="M4 20c.500-3.500 3-5 6-5 1.500 0 2.900.400 4 1.200M18 14v6M15 17h6"/></svg>',
    people: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><circle cx="9" cy="8" r="3.5"/><path d="M3 20c.5-3.5 3-5 6-5s5.500 1.500 6 5M16 5a3.500 3.500 0 0 1 0 6.500M18 15.500c1.800.700 2.700 2.200 3 4.500"/></svg>',
    files: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/></svg>',
    mute: '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><path d="M6 8a6 6 0 0 1 9-5.200M18 9c.200 6 3 8 3 8H8M10.300 21a1.900 1.900 0 0 0 3.400 0M4 3l17 17"/></svg>',
    chat: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/></svg>',
    search: '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink: 0"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>',
  };
  const style = document.createElement('style');
  style.textContent = `
  .dx-step{flex:none;max-width:100%;padding:6px 12px;color:#2457d6;background:white;border:0}
  .dx-pin,.dx-btn,.dx-tabs,.dx-line,.dx-row,.dx-file,.dx-event small,.dx-person,.dx-context,.dx-message,.dx-rights,.dx-search{display:flex;align-items:center;gap:10px}
  .dx-pin{flex:none;justify-content:space-between;background:#fafaf8;padding-right:12px;border-bottom:1px solid #ebebe8;gap:4px}
  .dx-pin .turn{flex:1;width:auto;border:none;padding-inline:12px;min-width:0}
  .dx-btn,.dx-tabs button,#dx-room button,.dx-row{border:0;font:inherit;cursor:pointer;background:transparent;color:inherit;font-weight:600}
  .dx-pin .dx-btn{background:#edf2fe;color:#2457d6;border-radius:20px;padding:8px 12px;font-size:13px;gap:6px}
  #dx-room .dx-rights{padding:3px;background:#f4f4f2;border-radius:13px;gap:0}
  .dx-tabs{margin:10px 0;gap:8px;overflow-x:auto}
  .dx-tabs button{flex:none;padding:8px 14px;border:1px solid #d6d8dc;border-radius:20px;font-size:14px;white-space:nowrap}
  .dx-tabs button[aria-pressed=true]{background:#16181d;border-color:#16181d;color:white}
  #dx-room .dx-rights button{flex:auto;padding:9px 3px;color:#5f6368;border-radius:10px;font-size:14px;white-space:nowrap}
  #dx-room .dx-rights button[aria-pressed=true]{background:white;color:#16181d;box-shadow:0 1px 3px #0002}
  .dx-row{width:100%;text-align:left;color:#16181d;font-size:15px;padding:13px 8px;border-bottom:1px solid #ebebe8}
  .dx-row>span:nth-child(2),.dx-person div,.dx-context div,#dx-room .dx-head b,#dx-room [data-dx=step] span,.dx-menu button span{flex:1;overflow-wrap:anywhere;min-width:0}
  .dx-row span:last-child{text-align:right;flex:none}
  .dx-row small,#dx-room small,.dx-file small{display:block;font-weight:400;font-size:13px;color:#5f6368;margin-top:3px}
  .dx-row i,.dx-notice i,.dx-tabs i,.dx-event i{display:inline-block;background:#2457d6;color:white;border-radius:20px;font:600 12px system-ui;padding:2px 6px;margin:3px 0 0 4px}
  .dx-tabs i{background:none;color:#2457d6;padding:0;margin:0 0 0 6px;font-size:14px}.dx-tabs button[aria-pressed=true] i{color:white}
  .dx-mark,.dx-avatar{flex:none;display:grid;place-items:center;width:38px;height:38px;color:white;border-radius:50%;font-size:15px;font-weight:600}
  .dx-mark{color:#6d3fd1;background:#f1ebfe;border-radius:12px}.dx-done .dx-mark{background:#f4f4f2;color:#5f6368}
  .dx-done b,.dx-row.dx-done>span:nth-child(2){color:#5f6368}.dx-tick{color:#15803d;margin-left:auto}
  .dx-event{display:grid;gap:7px;background:#f1ebfe;color:#3c4043;padding:15px;border-radius:16px;flex:1;min-width:0;overflow-wrap:anywhere;line-height:1.45;font-size:14px}
  .g-av.dx-bot{background:#6d3fd1;color:white}
  .dx-event b{font-size:16px;color:#16181d}.dx-event small,.dx-event button{color:#6d3fd1;font-weight:600}
  .dx-event button{background:white;border:1px solid #d6c6fa;border-radius:12px;padding:11px;margin-top:5px}.dx-event i{margin-left:auto}
  .dx-file{padding:11px;border-radius:12px;background:white;color:#16181d;margin:6px 0;overflow-wrap:anywhere;text-decoration:none;border:1px solid #ebebe8}
  .dx-file svg{color:#2457d6}.dx-file span{min-width:0}
  #dx-room{box-sizing:border-box;margin:auto;padding:0;border:none;width:min(100vw,510px);height:min(92dvh,800px);max-width:100vw;max-height:100dvh;border-radius:22px;color:#16181d;background:white;font:15px/1.4 Inter,system-ui,sans-serif;box-shadow:0 20px 80px #13245c38}
  #dx-room[open]{display:flex;flex-direction:column}#dx-room::backdrop{background:#16181d66}
  #dx-room [hidden]{display:none!important}#dx-room *{box-sizing:border-box}
  #dx-room button{font-size:14px;padding:8px;display:flex;justify-content:center;align-items:center;gap:5px}
  #dx-room button:disabled{opacity:.5}
  #dx-room .dx-head,#dx-room .dx-bottom{padding:10px 12px;background:white;flex:none}
  #dx-room .dx-head{gap:4px;border-bottom:1px solid #ebebe8}
  #dx-room .dx-head b{font-size:16px}#dx-room .dx-head small{margin:0}
  #dx-room [data-dx=resolve]{border:1px solid #d6d8dc;color:#15803d;border-radius:20px;font-size:13px}
  #dx-room [data-dx=step]{text-align:left;background:#fafaf8;border-bottom:1px solid #ebebe8;padding:11px 16px;font-size:13px;gap:10px}
  #dx-room input:not([type=checkbox]),#dx-room textarea{font:inherit;font-size:16px;background:white;border:1px solid #c9cbd1;border-radius:12px;padding:11px 13px;width:100%;resize:none;color:inherit}
  #dx-room .dx-scroll{min-height:0;flex:1;overflow:auto;padding:14px 18px;overscroll-behavior:contain}
  #dx-room .dx-menu{position:absolute;top:62px;right:12px;z-index:2;width:min(310px,92%);overflow:auto;max-height:65%;padding:8px 14px;background:white;border-radius:18px;box-shadow:0 6px 40px #16181d33}
  #dx-room .dx-menu[data-panel=menu]{width:min(260px,92%)}
  #dx-room .dx-menu button,#dx-room label{display:flex;align-items:center;gap:12px;width:100%;border-bottom:1px solid #ebebe8;text-align:left;padding:13px 2px;font-size:15px;font-weight:500}
  #dx-room .dx-menu button:last-child{border:0}
  #dx-room .dx-menu [data-dx=invite]{color:#2457d6}
  #dx-room .dx-message{align-items:flex-start;margin:10px 0;gap:7px}
  #dx-room .dx-message .dx-avatar{height:30px;width:30px;font-size:13px}
  #dx-room .dx-col{display:flex;flex-direction:column;align-items:flex-start;max-width:83%;min-width:0}
  #dx-room .dx-col.dx-right{align-items:flex-end;margin-left:auto}
  #dx-room .dx-col>small{font-size:11px;margin-top:3px}
  #dx-room .dx-bubble{max-width:100%;padding:10px 13px;border-radius:16px 16px 16px 4px;white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f4f2}
  #dx-room .dx-bubble strong{color:#2457d6}
  #dx-room .dx-own{background:#2457d6;color:white;border-radius:16px 16px 4px 16px}
  #dx-room .dx-own strong{color:white;text-decoration:underline}
  #dx-room .dx-system{text-align:center;color:#5f6368;font-size:12px;margin:12px 0}
  #dx-room .dx-system span{display:inline-block;background:#f4f4f2;border-radius:10px;padding:6px 11px}
  #dx-room .dx-error{color:#b42318;padding:0 14px;background:white}
  #dx-room .dx-bottom{padding-bottom:max(12px,env(safe-area-inset-bottom));border-top:1px solid #ebebe8}
  #dx-room .dx-bottom .dx-line{gap:4px}
  #dx-room .dx-bottom button{flex:none;min-width:40px;min-height:40px;border-radius:50%}
  #dx-room .dx-bottom textarea{min-width:0;border-radius:21px;background:#f4f4f2;border:0;padding:9px 14px}
  #dx-room .dx-primary{background:#2457d6;color:white}
  #dx-room .dx-tags{max-height:112px;overflow:auto}
  #dx-room .dx-tags button{color:#2457d6}
  #dx-room.dx-new{margin-bottom:0;border-radius:24px 24px 0 0;max-height:94dvh}
  #dx-room.dx-new:before{content:'';background:#d6d8dc;width:42px;height:5px;border-radius:9px;margin:9px auto 0;flex:none}
  #dx-room.dx-new .dx-head{border:none;padding:7px 18px 0}
  #dx-room.dx-new .dx-head b{font-size:22px;letter-spacing:-.01em}
  #dx-room.dx-new [data-dx=close]{font-weight:500;color:#2457d6;padding-right:0}
  #dx-room .dx-caption{color:#5f6368;font-weight:500;font-size:13px;margin:15px 0 6px}
  #dx-room .dx-context{background:#f4f4f2;border-radius:14px;padding:11px}
  #dx-room .dx-search{background:white;border:1px solid #d6d8dc;padding:0 14px;border-radius:24px;margin-top:10px}
  #dx-room .dx-cap{text-transform:uppercase;letter-spacing:.06em;font-size:12px}
  #dx-room .dx-search input[type=search]{background:transparent;border:0;padding-inline:0}
  #dx-room .dx-person{border-bottom:1px solid #ebebe8;padding:8px 0}
  #dx-room .dx-person button{color:#2457d6;padding-inline:0;font-size:13.5px}
  #dx-room .dx-person button[aria-pressed=true]{color:#5f6368;font-weight:400}
  #dx-room .dx-bottom>.dx-primary{width:100%;min-height:48px;font-size:16px;border-radius:14px}
  @media(max-width:560px){#dx-room{height:100dvh;border-radius:0}}
  @media(max-width:365px){.dx-pin .turn,.dx-pin .dx-btn,.dx-tabs button{padding-inline:5px;font-size:12px}#dx-room.dx-new .dx-head b{font-size:18px}}
  `;
  document.head.append(style);
  const dlg = document.createElement('dialog');
  dlg.id='dx-room';
  document.body.append(dlg);
  const find = q => dlg.querySelector(q);
  let rooms=[], tab=0, active=null, redraw, navigate, crmId, loading=false;
  const link = f => `<a class="dx-file" href="${base}/files/${encodeURIComponent(f.file||f.id)}">${icon.doc}<span>${esc(f.filename)}<small>${esc(f.filename.split('.').pop().toUpperCase())} · ${f.bytes>=1048576?(f.bytes/1048576).toLocaleString('ru',{maximumFractionDigits:1})+' МБ':Math.ceil(f.bytes/1024)+' КБ'} · v${esc(f.version)}</small></span></a>`;
  const stamp=at=>{const d=new Date(at),days=Math.round((new Date().setHours(0,0,0,0)-new Date(d).setHours(0,0,0,0))/864e5);
    if(!days)return time(at);if(days>6)return day(at);const w=d.toLocaleDateString('ru-RU',{weekday:'short'});return w[0].toUpperCase()+w.slice(1);};
  const tick=d=>d.resolved?`<span class="dx-tick">${icon.check}</span>`:'';
  const row = d => `<button type="button" class="dx-row ${d.resolved?'dx-done':''}" data-room="${d.id}"><span class="dx-mark">${icon.chat}</span><span>${esc(d.project)}<small>Шаг «${esc(d.title)}»</small></span><span><small>${stamp(d.updated)}</small>${d.unread?`<i>${d.unread}</i>`:tick(d)}</span></button>`;
  // Use the same columns as the project feed. CRM keeps its own compact rows.
  function notificationRow(d){
    return `<button type="button" class="gr-row dx-notice ${d.resolved?'dx-done':''}" data-room="${esc(d.id)}">
      <span class="sq dx-mark">${icon.chat}</span>
      <span class="gr-t">
        <span class="gr-1"><b>${esc(d.project)}</b><span>${stamp(d.updated)}</span></span>
        <span class="gr-3"><span>Шаг «${esc(d.title)}»</span>${d.unread?`<i>${esc(d.unread)}</i>`:tick(d)}</span>
      </span></button>`;
  }
  function list(){
    const group=(title,items)=>items.length?`<div class="cap">${title} · ${items.length}</div>`+items.map(notificationRow).join(''):'';
    if(tab===1)return rooms.length?group('Открытые',rooms.filter(d=>!d.resolved))+group('Решённые',rooms.filter(d=>d.resolved)):'<div class="cap">Обсуждений пока нет</div>';
    return group('Обсуждения',rooms.filter(d=>!d.resolved||d.unread));
  }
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
      if(docs.classList.contains('crm-discussion-files')){
        const rows=data.flatMap(d=>d.files.map(f=>`<div class="crm-document-row"><a href="${base}/files/${encodeURIComponent(f.file||f.id)}">${esc(f.filename)}</a><small>${esc(d.title)}</small></div>`)).join('');
        docs.innerHTML=rows?`<section class="crm-document-group"><h3>Файлы из обсуждений</h3>${rows}</section>`:'';
      }else{
        docs.innerHTML=data.flatMap(d=>d.files.map(f=>`<small>Из обсуждения «${esc(d.title)}» · ${esc(d.topic.slice(0,90))}</small>`+link(f))).join('');
      }
    }catch(e){list.textContent=e.message;docs.replaceChildren();}
  }
  function begin(){
    stopRecording(active);
    dlg.className='';
    active={posts:[],tags:new Set(),selected:new Set(),nonce:nonce()};
    dlg.innerHTML='<div class="dx-head dx-line"><button data-dx="close">←</button>Открываю обсуждение…</div><div class="dx-error" role="alert"></div>';
    if(!dlg.open) dlg.showModal();
    return active;
  }
  const error=e=>{if(find('.dx-error'))find('.dx-error').textContent=e.message || 'Проверьте соединение';};
  const closeBtn=`<button type="button" data-dx="close" aria-label="Назад">${icon.back}</button>`;
  const composer=`<div class="dx-tags"></div><div class="dx-line"><button type="button" data-dx="file" aria-label="Прикрепить файл">${icon.plus}</button><textarea rows="1" maxlength="10000" placeholder="Сообщение"></textarea><button type="button" aria-label="Записать голосовое сообщение" data-dx="record">${icon.mic}</button><button class="dx-primary" data-dx="send" aria-label="Отправить">${icon.send}</button></div><input type="file" hidden><small class="dx-filename"></small>`;
  const tone=name=>['#2457D6','#BE185D','#0F7490','#6D3FD1','#B45309'][(name||'').charCodeAt(0)%5]||'#2457D6';
  const avatar=name=>`<span aria-hidden="true" class="dx-avatar" style="background:${tone(name)}">${esc((name||'?')[0])}</span>`;
  function roster(a){
    const query=find('input[type=search]').value.trim().toLowerCase();
    const person=(id,p,author=false)=>`<div class="dx-person">${avatar(p.name)}<div><b>${esc(p.name)}</b><small>${esc(p.roles.join(', '))}</small></div>${author?'<small>Автор</small>':`<button data-dx="toggle" data-uid="${esc(id)}" aria-pressed="${a.selected.has(id)}">${a.selected.has(id)?'Убрать':'+ Добавить'}</button>`}</div>`;
    const others=Object.entries(a.people).filter(([id])=>id!==a.me);
    find('.dx-selected').innerHTML=person(a.me,a.people[a.me]||{name:'Вы',roles:[]},true)+others.filter(([id])=>a.selected.has(id)).map(([id,p])=>person(id,p)).join('');
    find('.dx-available').innerHTML=others.filter(([id,p])=>!a.selected.has(id)&&[p.name,...p.roles].join(' ').toLowerCase().includes(query)).map(([id,p])=>person(id,p)).join('')||`<small>${query?'Никого не нашли':'Все сотрудники выбраны'}</small>`;
  }
  function rights(write){
    for(const b of dlg.querySelectorAll('[data-dx=rights]')) b.setAttribute('aria-pressed',String((b.dataset.mode==='write')===write));
  }
  function choices(a,exclude=[]){
    return Object.entries(a.people).filter(([id])=>id!==a.me&&!exclude.includes(id)).map(([id,p])=>
      `<label><input type="checkbox" value="${esc(id)}"> ${esc(p.name)} <small>${esc(p.roles.join(', '))}</small></label>`).join('') || 'Все сотрудники уже в обсуждении';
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
    if(!saved||active!==a||!find('textarea')||find('textarea').value)return;
    const {data,file}=saved;
    a.nonce=data.nonce;a.tags=new Set(data.tags);a.attachment=file;
    find('textarea').value=data.text;
    if(file&&find('.dx-filename'))find('.dx-filename').textContent=file.name;
    if(!a.room){
      rights(data.write);
      a.selected=new Set(data.add.filter(id=>a.people[id]));
      roster(a);
    }
    find('.dx-error').textContent='Восстановлено неотправленное сообщение. Проверьте и отправьте ещё раз.';
  }
  async function start(task,project){
    const a=begin();
    Object.assign(a,await api('/task/'+encodeURIComponent(task)),{task});
    if(a!==active)return;
    if(a.active)return openRoom(a.active);
    dlg.className='dx-new';
    dlg.innerHTML=`<div class="dx-head dx-line"><b>Новое обсуждение</b><button data-dx="close">Отмена</button></div>
      <div class="dx-scroll">
        <div class="dx-context">${avatar(project)}<div><b>${esc(project)}</b><small>Шаг «${esc(a.title)}»</small></div></div>
        <div class="dx-caption">Что обсудить</div>
        <textarea aria-label="Что обсудить" maxlength="10000" rows="3" placeholder="Напишите вопрос, позовите коллегу через @"></textarea><div class="dx-tags"></div>
        <small>Можно пригласить любого сотрудника. Он увидит переписку и файлы обсуждения.</small><div class="dx-search">${icon.search}<input type="search" placeholder="Поиск по имени или роли"></div>
        <div class="dx-caption dx-cap">Участники</div><div class="dx-selected"></div>
        <div class="dx-caption dx-cap">Все сотрудники</div><div class="dx-available"></div>
        <div class="dx-caption">Остальные участники сделки</div>
        <div class="dx-rights" role="group" aria-label="Остальные участники сделки"><button data-dx="rights" data-mode="read" aria-pressed="true">Могут читать</button><button data-dx="rights" data-mode="write" aria-pressed="false">Могут писать</button></div></div>
      <div class="dx-error" role="alert"></div><div class="dx-bottom"><button class="dx-primary" data-dx="send">Открыть обсуждение</button></div>`;
    roster(a);
    await restore(a);
  }
  function bubble(a,m){
    const who=esc(m.author);
    if(m.kind==='invite'||m.kind==='resolve')return `<div class="dx-system"><span>${m.kind==='invite'?who+' добавил(а): '+esc(m.body):'Обсуждение решено · '+who}</span></div>`;
    let body=esc(m.body);
    for(const id of JSON.parse(m.mentions)){
      const name=esc(a.members[id]);
      if(name)body=body.replaceAll('@'+name,`<strong>@${name}</strong>`);
    }
    const own=m.uid===a.me;
    return (m.kind==='open'?`<div class="dx-system"><span>${who} открыл обсуждение · ${new Date(m.at).toDateString()===new Date().toDateString()?'сегодня':day(m.at)}</span></div>`:'')+
      `<div class="dx-message">${own?'':avatar(m.author)}<div class="dx-col ${own?'dx-right':''}"><div class="dx-bubble ${own?'dx-own':''}">${own?'':`<b style="color:${tone(m.author)}">${who}</b><br>`}${body}${m.file?link(m):''}</div><small title="${day(m.at)}">${time(m.at)}</small></div></div>`;
  }
  function header(a){
    const d=a.room;
    const n=Object.keys(a.members).length;
    const suffix=n%100>=11&&n%100<=14?'ов':n%10===1?'':n%10>=2&&n%10<=4?'а':'ов';
    find('.dx-head').innerHTML=closeBtn+`<b>${esc(d.project)}<small>Обсуждение · ${n} участник${suffix}</small></b>`+
      (d.resolved?'✓ Решено':d.owner===a.me?`<button data-dx="resolve">${icon.check} Решено</button>`:'')+`<button data-dx="menu" aria-label="Меню">${icon.menu}</button>`;
  }
  async function openRoom(id){
    const a=begin();
    a.id=id;
    Object.assign(a,await api('/'+id));
    if(active!==a)return;
    dlg.innerHTML=`<div class="dx-head dx-line"></div><button data-dx="step" ${a.can_open_step===false?"disabled":""}>${icon.pin}<span>Шаг «${esc(a.room.title)}»</span>${a.can_open_step===false?"":icon.arrow}</button><div class="dx-menu" hidden></div>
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
    const item=(k,v,n='')=>`<button data-dx="${k}">${icon[k]||''}<span>${v}</span><small>${n}</small></button>`;
    if(action==='menu'&&!el.hidden){el.hidden=true;return;}
    el.hidden=false;
    el.dataset.panel=action;
    if(action==='people')el.innerHTML=Object.values(a.members).map(name=>`<div class="dx-person">${avatar(name)}${esc(name)}</div>`).join('');
    else if(action==='files')el.innerHTML=a.posts.filter(m=>m.file).map(link).join('')||'Файлов пока нет';
    else if(action==='add')el.innerHTML='<small>Приглашённые увидят всю переписку и файлы этого обсуждения.</small><input type="search" placeholder="Поиск по имени или роли">'+choices(a,Object.keys(a.members))+item('invite','Добавить');
    else el.innerHTML=(!a.room.resolved?item('add','Добавить человека'):'')+item('people','Участники',Object.keys(a.members).length)+item('files','Файлы',a.posts.filter(m=>m.file).length)+
      (a.members[a.me]&&!a.room.resolved?item('mute',a.muted?'Включить звук':'Без звука'):'');
  }
  dlg.addEventListener('input',e=>{
    const a=active,el=e.target;
    if(el.type==='search'){
      if(!a.room)return roster(a);
      dlg.querySelectorAll('label').forEach(l=>l.hidden=!l.textContent.toLowerCase().includes(el.value.toLowerCase()));
    }
    if(el.tagName!=='TEXTAREA')return;
    if(a.room){el.style.height='auto';el.style.height=Math.min(120,el.scrollHeight+2)+'px';}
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
        button.innerHTML=icon.mic;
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
    if(a.retry&&['toggle','rights'].includes(action)){a.retry=false;a.nonce=nonce();}
    if(action==='rights')return rights(button.dataset.mode==='write');
    if(action==='toggle'){
      const id=button.dataset.uid;
      if(a.selected.delete(id)){
        if(a.tags.delete(id)) find('textarea').value=find('textarea').value.replaceAll('@'+a.people[id].name,a.people[id].name);
      }else a.selected.add(id);
      return roster(a);
    }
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
        if(!a.room){a.selected.add(uid);roster(a);}
      }else field.setRangeText('@',field.selectionStart,field.selectionEnd,'end');
      field.focus();field.dispatchEvent(new Event('input',{bubbles:true}));return;
    }
    const data={action,id:a.id,sender:a.me},file=find('input[type=file]')?.files[0] || a.attachment;
    const checked=()=>Array.from(dlg.querySelectorAll('label input:checked'),el=>el.value);
    if(action==='send'){
      const text=field.value.trim();
      if(!text&&!file)throw Error('Введите сообщение');
      if(file?.size>52428800)throw Error('Максимальный размер файла 50 МБ');
      const tags=[...a.tags].filter(id=>a.people[id]&&text.includes('@'+a.people[id].name));
      const add=a.room?tags.filter(id=>!a.members[id]):[...a.selected];
      if(!a.room&&tags.some(id=>!add.includes(id)))throw Error('Уберите упоминание или добавьте участника');
      if(a.room&&add.length&&!confirm('Добавить в обсуждение '+add.map(id=>a.people[id].name).join(', ')+'?'))return;
      Object.assign(data,{action:a.room?'text':'open',task:a.task,nonce:a.nonce,text,tags,add,write:find('[data-mode=write]')?.getAttribute('aria-pressed')==='true'});
    }
    if(action==='invite'){data.add=checked();if(!data.add.length)throw Error('Выберите участника');}
    if(action==='mute')data.mute=!a.muted;
    if(action==='resolve'&&!confirm('Завершить обсуждение? История останется доступна.'))return;
    a.busy=true;button.disabled=true;find('.dx-error').textContent='';
    try{
      if(action==='send'){field.readOnly=true;await savePending(a,{data,file});}
      const result=await api('',data,action==='send'?file:null);
      if(action==='send')await clearPending(a);
      if(a!==active)return;
      if(data.action!=='text')return await openRoom(result.id);
      field.value='';field.style.height='';find('input[type=file]').value='';find('.dx-filename').textContent='';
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
    const panel=find('.dx-menu');
    if(panel&&!panel.hidden&&!panel.contains(e.target)&&b?.dataset.dx!=='menu')panel.hidden=true;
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
  const inbox=document.getElementById('discussion-inbox');
  if(inbox){
    redraw=()=>{
      inbox.hidden=!rooms.length;
      inbox.querySelector('summary').textContent='Обсуждения · '+rooms.length;
      inbox.querySelector('div').innerHTML=rooms.map(row).join('');
    };
    refresh();
  }
  setInterval(refresh,9000);
  const events=p=>rooms.filter(d=>d.deal===p.id).flatMap(d=>[
    {at:d.opened,dx:d,title:d.creator+' открыл обсуждение'},
    ...(d.resolved?[{at:d.resolved,dx:d,done:true,title:'Обсуждение решено · '+d.title}]:[])
  ]);
  return {
    crm,
    init(draw,go){redraw=draw;navigate=go;refresh();},
    count:()=>rooms.reduce((n,r)=>n+Number(r.alerts),0),
    pin(t,p){
      if(!t)return '';
      const d=rooms.find(r=>!r.resolved&&r.deal===p.id&&(r.task===t.id||r.step===t.step_id));
      return `<button class="dx-btn" ${d?'data-room="'+d.id+'"':'data-dx-task="'+esc(t.id)+'" data-project="'+esc(p.name)+'"'}>${icon.chat}${d?'Обсуждение'+(d.unread?' · '+d.unread:''):'Открыть обсуждение'}</button>`;
    },
    tabs:()=>`<div class="dx-tabs">${['Все','Обсуждения','Лента ЖК'].map((v,i)=>`<button data-dx-tab="${i}" aria-pressed="${tab===i}">${v}${i===1&&rooms.some(d=>d.alerts)?`<i>${rooms.filter(d=>d.alerts).length}</i>`:''}</button>`).join('')}</div>`,
    get tab(){return tab;},
    list,
    events,
    card:({dx:d,done})=>`<div class="g-row"><span class="g-av dx-bot">${icon.chat}</span><div class="dx-event"><small>Entryx AI · обсуждение</small><b>${done?esc(d.resolver)+' · Обсуждение решено':esc(d.creator)+' открыл обсуждение'}</b>Шаг «${esc(d.title)}». ${esc(d.topic.slice(0,150))}<button class="dx-btn" data-room="${d.id}">${icon.chat} Зайти в обсуждение ${d.unread?`<i>${d.unread}</i>`:''}</button></div></div>`
  };
})();
