// The form is the single draft for both entry points. Never post on chat input.
const salesIntake = (() => {
  const el = id => document.getElementById(id);
  const form = el('new-deal-form'), dialog = el('new-deal-dialog'), source = el('deal-source');
  const clip = '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#2457ed" stroke-width="2"><path d="M20 10 10 20a6 6 0 0 1-8-8L12 2a4 4 0 0 1 6 6L8 18a2 2 0 0 1-3-3l9-9"/></svg>';
  el('sale-icon').innerHTML = clip;
  const types = ['Технические','Межкомнатные','Квартирные','Разные'];
  const channels = ['Звонок','WhatsApp','Тендер','Повторный'];
  function choices(id,key,items) {
    for (const item of items) {
      const label = document.createElement('label');
      label.innerHTML = '<input type="radio" name="'+key+'" value="'+item+'"><span>'+item+'</span>';
      el(id).append(label);
    }
  }
  choices('deal-types','doorType',types);
  choices('deal-channels','channel',channels);
  fetch('/api/whoami').then(r=>r.ok?r.json():null).then(async user=>{
    if(!user)return;
    const row=el('deal-manager-row'),pick=row.querySelector('select');
    row.hidden=false;
    if (!user.admin) {
      pick.replaceChildren(new Option(user.name, user.login, true, true));
      pick.disabled = true;
      return;
    }
    pick.replaceChildren(new Option('Выберите менеджера', ''));
    pick.required=true;
    const r=await fetch('/api/sales/managers');
    if(r.ok)pick.append(...(await r.json()).map(m=>new Option(m.name,m.login)));
  }).catch(()=>{});
  const data = () => Object.fromEntries([...new FormData(form)].map(([k,v])=>[k,v.trim()]).filter(([,v])=>v));
  let file, reading, sending, chat, turns, note, error, spec, known = [], generation = 0;
  const question = d => !d.name?'Как называется ЖК или объект?':!d.customerCompany?'Кто заказчик?':'';
  const norm = x => (x||'').toLowerCase().replace(/^жк\s+/,'').replace(/[^а-яёa-z0-9]/g,'');
  function warning(d) {
    const similar = (a,b) => a && b && (a===b || (Math.min(a.length,b.length)>3 && (a.includes(b)||b.includes(a))));
    const hit = known.find(x=>similar(norm(x.name),norm(d.name))) ||
                known.find(x=>similar(norm(x.customerCompany),norm(d.customerCompany)));
    if(!hit)return '';
    return '<p>Похоже, такая сделка уже есть — '+esc(hit.name)+' · '+esc(hit.stage==='SALES_NEW'?'П1':hit.stage)+
      '. <a href="/app?agent=manager#deal='+encodeURIComponent(hit.id)+'">Открыть её</a> или создать новую?</p>';
  }
  function refresh() {
    const draft = data();
    const startsWithContract = draft.startStage === 'DOGOVOR';
    el('deal-upload').hidden = startsWithContract;
    el('deal-contract-hint').hidden = !startsWithContract;
    el('sale-warning').innerHTML = warning(draft);
    el('sale-warning').hidden = !el('sale-warning').innerHTML;
    el('new-deal-send').disabled = !!(question(data()) || sending || reading);
    el('new-deal-send').textContent = sending?'Создаю…':'Создать сделку';
    const quantity = data().doorsCount;
    const specCount = spec?.fields?.doorsCount;
    const mismatch = quantity && specCount && Number(quantity) !== Number(specCount)
      ? ` · В форме ${quantity} шт., в ТЗ ${specCount} шт. Проверьте количество.` : '';
    el('sale-file').textContent = file ? file.name+' · '+note+mismatch : 'PDF, Word или Excel до 25 МБ';
    el('new-deal-error').hidden = !error;
    el('new-deal-error').textContent = error || '';
    if(chat && !dialog.open && S.scr==='achat'){S.followSend=true;renderPhone();}
  }
  async function suggest(id) {
    try {
      const r = await fetch('/api/sales/suggestions');
      if(!r.ok)return;
      const rows = await r.json();
      if(id!==generation)return;
      known=rows;
      for(const [list,key] of [['sale-objects','name'],['sale-companies','customerCompany']])
        el(list).innerHTML = [...new Set(rows.map(x=>x[key]).filter(Boolean))].map(x=>'<option value="'+esc(x)+'"></option>').join('');
      refresh();
    } catch { /* free text remains available */ }
  }
  function reset() {
    generation++;
    form.reset(); source.value=''; file=null; spec=null; chat=false; turns=[]; reading=false; note=''; error='';
  }
  function open(edit=false) {
    if(sending)return;
    if(!edit){reset();suggest(generation);}
    dialog.showModal();dialog.scrollTop=0;refresh();
  }
  function fill(fields) {
    for(const [k,v] of Object.entries(fields))
      if(v && form.elements.namedItem(k)) form.elements.namedItem(k).value=v;
  }
  function message(key,text) {
    if(S.agent!=='manager'||!['a','today'].includes(key)||sending)return false;
    const prefix=/^\/?(?:новая сделка|созда(?:й|ть)(?: новую)? сделку|заведи(?: новую)? сделку)[\s:,.!–-]*/i;
    if(!chat && !prefix.test(text))return false;
    if(!chat && NEW_DEAL.test(text) && !/^новая сделка/i.test(text))return false;
    if(!chat || (prefix.test(text)&&!question(data())&&!file)){reset();chat=true;suggest(generation);}
    const raw=text.replace(prefix,'').trim(), d=data();
    const fields={
      name:raw.match(/(?:^|[\s,])(ЖК\s+[^,;\n]+?)(?=\s+заказчик|[,;\n]|$)/i)?.[1],
      customerCompany:raw.match(/заказчик[а]?\s*[:–-]?\s*([^,;\n]+)/i)?.[1],
      contactPhone:raw.match(/\+?[78][\d ()-]{9,18}\d/)?.[0],
      doorsCount:raw.match(/(\d+)\s+(?:[а-я]+\s+)?двер/i)?.[1],
      doorType:types.find(t=>raw.toLowerCase().includes(t.slice(0,-2).toLowerCase())),
      channel:channels.find(t=>raw.toLowerCase().includes(t.toLowerCase()))
    };
    if(!fields.name && !fields.customerCompany && !fields.doorsCount && raw){
      if(!d.name)fields.name=raw.split(',')[0];
      else if(!d.customerCompany)fields.customerCompany=raw;
      else if(fields.contactPhone)fields.contactName=raw.replace(fields.contactPhone,'').split(',')[0].trim();
      else return false;
    }
    fill(fields);
    if(turns.length)turns[turns.length-1].reply=question(d);
    turns.push({text});
    if(key==='today')go('achat');
    refresh();return true;
  }
  function html() {
    if(!chat || S.agent!=='manager')return '';
    const d=data(), q=question(d);
    const row=(k,v)=>'<div class="sale-row"><span class="sale-note">'+k+'</span><b>'+esc(v||'—')+'</b></div>';
    return turns.map(t=>'<div class="sale-user">'+esc(t.text)+'</div>'+esc(t.reply)).join('')+
      '<div class="sale-preview">'+(file?clip+esc(file.name)+' · '+esc(note):'')+'</div>'+
      (error?'<p role="alert">'+esc(error)+'</p>':'')+
      (reading?'':q?esc(q):'<p>Готово, проверьте:</p><div class="sale-card"><small><mark>Черновик сделки</mark> ещё не создана</small><b>'+esc(d.name)+'</b>'+
      row('Заказчик',d.customerCompany)+row('Контакт',[d.contactName,d.contactPhone].filter(Boolean).join(' · '))+
      row('Двери',[d.doorsCount,d.doorType].filter(Boolean).join(' '))+
      (d.startStage === 'DOGOVOR' ? '' : row('ТЗ',file?.name))+
      row('Начальный этап',d.startStage === 'DOGOVOR' ? 'Договор с заказчиком' : 'П1 · Новая сделка')+
      row('Ответственный',(S.who?.split(' · ')[0]||S.login)+' (вы)')+warning(d)+
      '<div class="sale-row"><button class="sale-submit" data-sale-create '+(sending?'disabled':'')+'>Создать сделку</button><button class="sale-edit" data-sale-edit>Изменить</button></div></div>');
  }
  async function request(path,options) {
    const r=await fetch('/api/sales/'+path,{method:'POST',...options});
    const result=await r.json().catch(()=>({}));
    if(!r.ok)throw Error(typeof result.detail==='string'?result.detail:'Проверьте поля сделки и права доступа.');
    return result;
  }
  source.onchange=async()=>{
    const selected=source.files[0];if(!selected||sending||data().startStage==='DOGOVOR')return;
    if(!dialog.open&&!chat){reset();chat=true;suggest(generation);}
    file=selected;spec=null;source.value='';reading=true;error='';note='Разбираю спецификацию…';refresh();
    const body=new FormData();body.append('file',selected);
    try {
      const result=await request('preview',{body});
      if(file!==selected)return;
      const current=data();
      fill(Object.fromEntries(Object.entries(result.fields).filter(([k])=>!current[k])));
      spec=result;
      const facts=result.fields;
      note=result.warning || ['ТЗ',facts.doorType,facts.doorsCount && facts.doorsCount+' шт.',result.size].filter(Boolean).join(' · ');
    }catch(e){if(file===selected){error=e.message;file=null;}}
    finally{if(!file||file===selected){reading=false;refresh();}}
  };
  async function create() {
    const d=data();
    if(sending||reading||question(d))return;
    if(!form.checkValidity()){open(true);form.reportValidity();return;}
    if(warning(d)){
      if(!confirm('Похожая сделка уже существует. Создать новую?'))return;
      d.confirmedDuplicate=true;
    }
    sending=true;error='';refresh();
    try{
      const body=new FormData();body.append('draft',JSON.stringify(d));
      const sourceFile = d.startStage === 'DOGOVOR' ? null : file;
      if(sourceFile)body.append('file',sourceFile);
      const result=await request(sourceFile?'with-source':'deals',sourceFile?{body}:{headers:{'Content-Type':'application/json'},body:JSON.stringify(d)});
      dialog.close();reset();
      if(document.body.classList.contains('mobile-shell-open')||S.agent!=='manager'){location.assign(result.url);return;}
      await loadMe();go('pchat',result.id);
    }catch(e){error=e.message;}
    finally{sending=false;refresh();}
  }
  el('deal-upload').onclick=()=>source.click();
  el('new-deal-cancel').onclick=()=>dialog.close();
  dialog.onclose=()=>{if(chat)refresh();};
  form.oninput=refresh;
  form.onsubmit=e=>{e.preventDefault();e.stopPropagation();create();};
  document.addEventListener('click',e=>{
    const b=e.target.closest('button,input');
    if(!b)return;
    if(b.matches('[data-sale-open]'))open();
    if(b.matches('[data-sale-edit]'))open(true);
    if(b.matches('[data-sale-create]'))create();
    if(b.id==='q-today'&&S.agent==='manager'){go('achat');el('in-a')?.focus();}
  });
  reset();
  return {open,reset,html,message,clip};
})();
