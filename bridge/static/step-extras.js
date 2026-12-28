window.StepExtras = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const sheet=document.createElement('dialog');
  sheet.className='xf-sheet';
  const style=document.createElement('style');
  style.textContent=`
  .xf-sheet,.xf-panel{font:14px/1.45 system-ui,sans-serif;color:#17294a;text-align:left;overflow-wrap:anywhere;min-width:0}
  .xf-sheet{box-sizing:border-box;background:white;position:fixed;inset:auto 0 0;margin:0 auto;border:none;border-radius:24px 24px 0 0;padding:18px 18px max(22px,env(safe-area-inset-bottom));width:min(100%,500px);max-width:100%;max-height:90dvh;overflow:auto;box-shadow:0 -10px 40px #152e5d24}
  .xf-sheet::backdrop{background:#101d3c66}
  .xf-sheet button,.xf-panel button,.xf-sheet a{font:600 14px system-ui;cursor:pointer;border:none;background:#edf4ff;color:#1954dd;border-radius:12px;padding:12px;min-height:42px;text-align:center;display:block;width:100%;box-sizing:border-box;margin:6px 0;text-decoration:none}
  .xf-panel{margin:8px 0}.xf-panel:empty{display:none}
  .xf-panel .xf-compact{width:auto;padding:4px 0;min-height:32px;background:none;text-align:left}
  section.art>.xf-panel{margin:0;padding:12px 18px 14px;border-top:1px solid #e6ebf4}section.art>.xf-panel:empty{display:none}
  .xf-sheet .xf-main{background:#2457ed;color:white}.xf-sheet .xf-remove{color:#b42336;background:#fff1f2}
  .xf-sheet button:disabled{opacity:.6;cursor:wait}
  .xf-sheet small,.xf-panel small{display:block;font:12px/1.5 system-ui;color:#61708b}
  .xf-row{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:9px 0;border-bottom:1px solid #e6ebf4}
  .xf-row>div{min-width:0;flex:1}.xf-row button{width:auto;flex:none;margin:0;background:transparent}
  .xf-row a{color:#193a80;text-decoration:none}.xf-sheet input{box-sizing:border-box;width:100%;font:16px system-ui;padding:10px;background:#f4f6fb;border-radius:10px;border:1px solid #d8dfec;color:#17294a;margin:8px 0}
  .xf-sheet .xf-error{color:#b42336}.xf-sheet h2{font:650 19px system-ui;margin:0}
  .xf-panel .xf-late{color:#2051c0}.xf-sheet .xf-foot{position:sticky;bottom:0;background:white;padding-top:5px}`;
  document.head.append(style);
  const cache=new Map(), active=new Map();
  const api=async(url,body)=>{
    const r=await fetch('/api/step-extras/'+encodeURIComponent(url),body?{method:'POST',headers:{'X-Entryx':'extras'},body}:{cache:'no-store'});
    const x=await r.json();
    if(!r.ok)throw Error(typeof x.detail==='string'?x.detail:'Не удалось сохранить файл');
    return x;
  };
  const btn=(a,title,cl='')=>`<button type="button" class="${cl}" data-xf="${esc(a)}">${title}</button>`;
  const link=f=>`/step-files/${encodeURIComponent(f.id)}`;
  const count=n=>n+' '+(n%100>=11&&n%100<=14?'файлов':n%10===1?'файл':n%10>=2&&n%10<=4?'файла':'файлов');
  function panel(tid,t,crm,mode){
    const rows=t.files.map(f=>`<div class="xf-row"><div><a href="${link(f)}" target="_blank" rel="noopener">${esc(f.name)}</a>
      <small>${esc(f.note||'Без описания')}</small><small>${esc(f.author)} · ${esc(new Date(f.at).toLocaleString('ru-RU'))}</small>
      ${f.late?'<small class="xf-late">Добавлен после завершения</small>':''}</div>
      <button type="button" aria-label="Меню файла ${esc(f.name)}" data-xf="menu" data-fid="${esc(f.id)}">⋯</button></div>`).join('');
    const add=t.add && mode!=='read';
    if(!add&&!rows)return '';
    return `<div data-xid="${esc(tid)}">${crm?'<small>'+esc(t.step)+' · '+esc(t.title)+(t.done?' · Завершён':'')+'</small>':''}
      ${rows?'<b>Дополнительные файлы · '+t.files.length+'</b>'+rows:''}
      ${add?mode==='compact'?btn('add','+ ещё файл','xf-compact'):btn('add','＋ Добавить ещё файл'):''}</div>`;
  }
  function documentRows(data) {
    const shortDay = new Intl.DateTimeFormat('ru-RU', {day:'2-digit', month:'2-digit', timeZone:'Asia/Almaty'});
    const rows = Object.entries(data).flatMap(([tid, task]) => task.files.map(f =>
      `<div class="crm-document-row" data-xid="${esc(tid)}">
        <a href="${link(f)}" target="_blank" rel="noopener" title="${esc(f.note || task.title)}">${esc(f.name)}</a>
        <small>${esc(f.author)} · ${esc(shortDay.format(new Date(f.at)))}</small>
        <button type="button" class="crm-document-menu" data-xf="menu" data-fid="${esc(f.id)}" aria-label="Меню файла ${esc(f.name)}">⋯</button></div>`)).join('');
    return rows ? `<section class="crm-document-group"><h3>Дополнительные файлы</h3>${rows}</section>` : '';
  }
  function documentRows(data) {
    const shortDay = new Intl.DateTimeFormat('ru-RU', {day:'2-digit', month:'2-digit', timeZone:'Asia/Almaty'});
    const rows = Object.entries(data).flatMap(([tid, task]) => task.files.map(f =>
      `<div class="crm-document-row" data-xid="${esc(tid)}">
        <a href="${link(f)}" target="_blank" rel="noopener" title="${esc(f.note || task.title)}">${esc(f.name)}</a>
        <small>${esc(f.author)} · ${esc(shortDay.format(new Date(f.at)))}</small>
        <button type="button" class="crm-document-menu" data-xf="menu" data-fid="${esc(f.id)}" aria-label="Меню файла ${esc(f.name)}">⋯</button></div>`)).join('');
    return rows ? `<section class="crm-document-group"><h3>Дополнительные файлы</h3>${rows}</section>` : '';
  }
  function paint(deal,data){
    document.querySelectorAll('[data-xdeal]').forEach(el=>{
      if(el.dataset.xdeal!==deal)return;
      if(el.dataset.xmode==='documents'){
        el.innerHTML=documentRows(data);
        return;
      }
      const id=el.dataset.xstep;
      el.innerHTML=id?(data[id]?panel(id,data[id],false,el.dataset.xmode):''):
        Object.entries(data).map(([k,v])=>panel(k,v,true)).join('');
    });
  }
  async function refresh(deal,force=false){
    if(!deal)return;
    const old=cache.get(deal);
    if(old&&!force){paint(deal,old.data);if(Date.now()-old.at<6000)return;}
    if(active.has(deal)&&!force)return;
    const req=api(deal);active.set(deal,req);
    try{
      const data=await req;
      if(active.get(deal)!==req)return;
      cache.set(deal,{data,at:Date.now()});paint(deal,data);
    }catch(e){if(force)throw Error('Изменения сохранены. Обновите карточку.');}
    finally{if(active.get(deal)===req)active.delete(deal);}
  }
  let state;
  function show(title,html,back='close'){
    if(!sheet.isConnected)document.body.append(sheet);
    sheet.innerHTML=`<div class="xf-row"><h2>${esc(title)}</h2>${btn(back,'Отмена')}</div>${html}<div class="xf-error" role="alert"></div>`;
    if(!sheet.open)sheet.showModal();
  }
  function source(){
    show('Откуда взять файл?',btn('camera','Снять на камеру')+btn('photos','Выбрать из фото')+btn('files','Выбрать из файлов'),state.items.length?'list':'close');
  }
  function list(){
    const a=state.items;
    if(!a.length)return source();
    show('Добавить файлы',`<small>Выбрано ${count(a.length)}</small>`+
      a.map(({file,note,error},i)=>`<div class="xf-row"><div><b>${esc(file.name)}</b><small>${Math.ceil(file.size/1024)} КБ</small>
      <input maxlength="500" data-note="${i}" placeholder="Что это за файл? Необязательно" value="${esc(note)}">
      ${error?'<div class="xf-error">'+esc(error)+'</div>'+btn('retry:'+i,'Повторить'):''}</div>
      <button type="button" aria-label="Убрать файл" data-xf="remove:${i}">×</button></div>`).join('')+
      '<div class="xf-foot">'+btn('more','Выбрать ещё')+btn('upload','Загрузить '+count(a.length),'xf-main')+'</div>');
  }
  function pick(mode){
    const s=state,input=document.createElement('input');
    input.type='file';input.multiple=mode!=='camera'&&!s.replace;
    if(mode!=='files')input.accept='image/*';
    if(mode==='camera')input.setAttribute('capture','environment');
    input.onchange=()=>{
      if(s!==state||!sheet.open)return;
      for(const file of input.files)s.items.push({file,note:'',nonce:Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-')});
      if(s.replace&&s.items.length)show('Заменить файл',esc(s.items[0].file.name)+btn('upload','Заменить','xf-main'));
      else list();
    };
    input.click();
  }
  async function send(action,item={}){
    const body=new FormData();
    body.append('action',action);
    if(state.f)body.append('fid',state.f.id);
    if(item.file){body.append('file',item.file);body.append('nonce',item.nonce);}
    body.append('note',item.note||'');
    await api(state.tid,body);
  }
  sheet.addEventListener('input',e=>{if(e.target.dataset.note!==undefined)state.items[+e.target.dataset.note].note=e.target.value;});
  sheet.addEventListener('cancel',e=>{if(state.busy)e.preventDefault();});
  document.addEventListener('click',async e=>{
    const b=e.target.closest('[data-xf]');if(!b)return;
    e.preventDefault();e.stopImmediatePropagation();
    const [action,i]=b.dataset.xf.split(':');
    if(state?.busy)return;
    if(action==='add'||action==='menu'){
      const deal=b.closest('[data-xdeal]').dataset.xdeal,tid=b.closest('[data-xid]').dataset.xid;
      const f=cache.get(deal).data[tid].files.find(x=>x.id===b.dataset.fid);
      state={deal,tid,f,items:[]};
      if(action==='add')return source();
      return show(f.name,`<a href="${link(f)}" target="_blank" rel="noopener">Открыть</a>`+
        (f.edit?btn('edit','Изменить описание')+btn('replace','Заменить')+btn('delete','Удалить','xf-remove'):''));
    }
    const s=state;
    if(action==='close')return sheet.close();
    if(action==='more')return source();
    if(action==='list')return list();
    if(action==='remove'){s.items.splice(+i,1);return list();}
    if(['photos','camera','files'].includes(action))return pick(action);
    if(action==='edit')return show('Изменить описание',`<input maxlength="500" value="${esc(s.f.note)}" placeholder="Что это за файл?">`+btn('save','Сохранить','xf-main'));
    if(action==='replace'){s.replace=true;return source();}
    if(action==='delete')return show('Удалить файл?',esc(s.f.name)+btn('confirm','Удалить','xf-remove'));
    s.busy=true;
    sheet.querySelectorAll('button,input').forEach(x=>x.disabled=true);
    try{
      if(action==='save')await send('edit',{note:sheet.querySelector('input').value});
      else if(action==='confirm')await send('delete');
      else{
        const selected=action==='retry'?[s.items[+i]]:[...s.items];
        let n=0;
        for(const item of selected){
          b.textContent='Загрузка '+(++n)+' из '+selected.length;
          try{await send(s.replace?'replace':'add',item);s.items.splice(s.items.indexOf(item),1);}
          catch(err){item.error=err.message;if(s.replace)throw err;}
        }
      }
      await refresh(s.deal,true);
      if(s.items.length)list();else sheet.close();
    }catch(err){sheet.querySelector('[role=alert]').textContent=err.message;}
    finally{s.busy=false;sheet.querySelectorAll('button,input').forEach(x=>x.disabled=false);if(sheet.open&&s.replace)b.textContent='Повторить';}
  },true);
  async function targets(deal) {
    try { await refresh(deal, !cache.has(deal)); } catch { return []; }
    return Object.entries(cache.get(deal)?.data || {}).filter(([,task]) => task.add)
      .map(([id,task]) => ({id,title:task.title}));
  }
  function openAdd(deal,tid) {
    if (!cache.get(deal)?.data[tid]?.add || state?.busy) return;
    state={deal,tid,items:[]};
    source();
  }
  return {refresh,targets,openAdd,slot:(deal,id='',mode='')=>`<div class="xf-panel" data-xdeal="${esc(deal)}" data-xstep="${esc(id)}" data-xmode="${esc(mode)}"></div>`};
})();
