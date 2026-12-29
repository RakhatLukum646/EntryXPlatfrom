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
  let draftKey;
  const ready = fetch('/api/whoami').then(r=>r.ok?r.json():null).then(async user=>{
    if(!user)return;
    draftKey = 'new-deal:' + user.login;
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
  }).catch(()=>{}).then(async()=>{
    if (!draftKey) return;
    const saved = await EntryxFormDraft.read(draftKey);
    if (!saved) return;
    fill(saved.fields);
    ({picked, spec, tzAnswer, checked, note} = saved);
    file = picked[0];
    refresh();
    if (file && !spec) readFiles();
  });
  const data = () => Object.fromEntries([...new FormData(form)].map(([k,v])=>[k,v.trim()]).filter(([,v])=>v));
  let file, reading, sending, chat, turns, note, error, spec, known = [], generation = 0;
  // Выбранные файлы (несколько фото — один документ), похожие сделки и ответы по файлу.
  let picked = [], dups = [], dupName = '', dupTimer, tzAnswer = '', checked = '';
  function persist() {
    if (draftKey) EntryxFormDraft.save(draftKey, {fields:data(), picked, spec, tzAnswer, checked, note});
  }
  const question = d => !d.name?'Как называется ЖК или объект?':!d.customerCompany?'Кто заказчик?':'';
  function warning() {
    return dups.map(x => '<p>Похоже, сделка «'+esc(x.name)+'» уже есть ('+esc(x.stage)+', '+esc(x.manager)+').'+
      (x.id?' <a href="/app?agent=manager#deal='+encodeURIComponent(x.id)+'">Открыть её</a>':'')+'</p>').join('');
  }
  // Ищем на сервере: он видит все открытые сделки, в том числе чужие.
  function findDuplicates(name) {
    if(name===dupName)return;
    dupName=name; dups=[];
    clearTimeout(dupTimer);
    if(!name)return;
    dupTimer=setTimeout(async()=>{
      try {
        const r=await fetch('/api/sales/duplicates?name='+encodeURIComponent(name));
        if(r.ok && name===dupName){dups=await r.json();refresh();}
      } catch { /* сервер проверит ещё раз при создании */ }
    },300);
  }
  // Вопросы по файлу и порядок фото: кнопками рядом с файлом.
  function fileActions() {
    let out = '';
    if(picked.length>1) out += picked.map((f,i)=>'<div>'+(i+1)+'. '+esc(f.name)+(i?' <button type="button" data-sale-up="'+i+'">↑ выше</button>':'')+'</div>').join('');
    if(spec?.question && !tzAnswer) out += '<div>'+esc(spec.question)+' <button type="button" data-sale-tz="yes">Да</button> <button type="button" data-sale-tz="no">Нет, это другой документ</button></div>';
    if(spec?.needsConfirm && !checked) out += '<div>Проверьте сводку распознавания. <button type="button" data-sale-check="confirmed">Сводка верна</button> <button type="button" data-sale-check="skipped">Продолжить без проверки</button></div>';
    return out;
  }
  const waiting = () => !!(spec?.question && !tzAnswer) || !!(spec?.needsConfirm && !checked);
  function refresh() {
    const draft = data();
    const startsWithContract = draft.startStage === 'DOGOVOR';
    el('deal-upload').hidden = startsWithContract;
    el('deal-contract-hint').hidden = !startsWithContract;
    findDuplicates(draft.name || '');
    el('sale-warning').innerHTML = warning();
    el('sale-warning').hidden = !dups.length;
    el('new-deal-send').setAttribute('aria-busy', String(sending));
    el('new-deal-send').textContent = sending?'Создаю…':dups.length?'Всё равно создать новую':'Создать сделку';
    const quantity = data().doorsCount;
    const specCount = spec?.fields?.doorsCount;
    const mismatch = quantity && specCount && Number(quantity) !== Number(specCount)
      ? ` · В форме ${quantity} шт, в ТЗ ${specCount} шт. Какое верное?` : '';
    el('sale-file').textContent = file ? file.name+' · '+note+mismatch : 'PDF, фото, Excel, Word до 25 МБ';
    el('sale-file-actions').innerHTML = startsWithContract ? '' : fileActions();
    el('sale-file-actions').hidden = !el('sale-file-actions').innerHTML;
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
    form.reset(); source.value=''; file=null; spec=null; picked=[]; dups=[]; dupName=''; tzAnswer=''; checked=''; chat=false; turns=[]; reading=false; note=''; error='';
  }
  async function open(edit=false) {
    await ready;
    if(sending)return;
    if(!edit)suggest(generation);
    dialog.showModal();dialog.scrollTop=0;refresh();
  }
  function fill(fields) {
    for(const [k,v] of Object.entries(fields))
      if(v && form.elements.namedItem(k)) form.elements.namedItem(k).value=k === 'contactPhone' ? EntryxValidation.phone(v) : v;
  }
  function message(key,text) {
    if(S.agent!=='manager'||!['a','today'].includes(key)||sending)return false;
    const prefix=/^\/?(?:новая сделка|созда(?:й|ть)(?: новую)? сделку|заведи(?: новую)? сделку)[\s:,.!–-]*/i;
    if(!chat && !prefix.test(text))return false;
    if(!chat && NEW_DEAL.test(text) && !/^новая сделка/i.test(text))return false;
    if(!chat){chat=true;suggest(generation);}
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
    persist();refresh();return true;
  }
  function html() {
    if(!chat || S.agent!=='manager')return '';
    const d=data(), q=question(d), startsWithContract=d.startStage === 'DOGOVOR';
    const row=(k,v)=>'<div class="sale-row"><span class="sale-note">'+k+'</span><b>'+esc(v||'—')+'</b></div>';
    return turns.map(t=>'<div class="sale-user">'+esc(t.text)+'</div>'+esc(t.reply)).join('')+
      '<div class="sale-preview">'+(!startsWithContract && file?clip+esc(file.name)+' · '+esc(note):'')+'</div>'+
      (error?'<p role="alert">'+esc(error)+'</p>':'')+
      (reading && !startsWithContract?'':q?esc(q):'<p>Готово, проверьте:</p><div class="sale-card"><small><mark>Черновик сделки</mark> ещё не создана</small><b>'+esc(d.name)+'</b>'+
      row('Заказчик',d.customerCompany)+row('Контакт',[d.contactName,d.contactPhone].filter(Boolean).join(' · '))+
      row('Двери',[d.doorsCount,d.doorType].filter(Boolean).join(' '))+
      (d.startStage === 'DOGOVOR' ? '' : row('ТЗ',file?.name))+
      row('Начальный этап',d.startStage === 'DOGOVOR' ? 'Договор с заказчиком' : 'Новая сделка')+
      row('Ответственный',(S.who?.split(' · ')[0]||S.login)+' (вы)')+(startsWithContract?'':fileActions())+warning()+
      '<div class="sale-row"><button class="sale-submit" data-sale-create>'+(dups.length?'Всё равно создать':'Создать сделку')+'</button><button class="sale-edit" data-sale-edit>Изменить</button></div>'+
      '<button type="button" class="sale-discard" data-sale-discard'+(sending?' disabled':'')+'>Удалить</button></div>');
  }
  async function request(path,options) {
    const r=await fetch('/api/sales/'+path,{method:'POST',...options});
    const result=await r.json().catch(()=>({}));
    if(!r.ok)throw Error(typeof result.detail==='string'?result.detail:'Проверьте поля сделки и права доступа.');
    return result;
  }
  async function readFiles() {
    const selected=picked[0];
    file=selected;spec=null;tzAnswer='';checked='';reading=true;error='';note='Разбираю спецификацию…';persist();refresh();
    const body=new FormData();picked.forEach(f=>body.append('file',f));
    const batch=picked;
    try {
      const result=await request('preview',{body});
      if(batch!==picked)return;
      const current=data();
      fill(Object.fromEntries(Object.entries(result.fields).filter(([k])=>!current[k])));
      spec=result;
      note=result.warning || result.summary || 'ТЗ';
    }catch(e){if(batch===picked){error=e.message;note='Не удалось распознать';}}
    finally{if(batch===picked){reading=false;persist();refresh();}}
  }
  source.onchange=()=>{
    if(!source.files[0]||sending||data().startStage==='DOGOVOR')return;
    if(!dialog.open&&!chat){chat=true;suggest(generation);}
    picked=Array.from(source.files);source.value='';
    readFiles();
  };
  async function create() {
    const d=data();
    const useSource = d.startStage !== 'DOGOVOR';
    if(sending)return;
    EntryxValidation.clear(form);
    const issues = EntryxValidation.inputs(form);
    if(useSource && (reading || waiting())) issues.push([
      el(reading ? 'deal-upload' : 'sale-file-actions'),
      reading ? 'Дождитесь распознавания файла.' : 'Ответьте на вопрос о документе или подтвердите сводку.'
    ]);
    if(issues.length){if(!dialog.open)await open(true);EntryxValidation.show(issues);return;}
    if(dups.length)d.confirmedDuplicate=true;  // кнопка уже называется «Всё равно создать»
    if(useSource&&tzAnswer)d.tzAnswer=tzAnswer;
    if(useSource&&checked)d.summaryChecked=checked;
    sending=true;error='';refresh();
    try{
      const body=new FormData();body.append('draft',JSON.stringify(d));
      const withSource = useSource && picked.length > 0;
      if(withSource)picked.forEach(f=>body.append('file',f));
      const result=await request(withSource?'with-source':'deals',withSource?{body}:{headers:{'Content-Type':'application/json'},body:JSON.stringify(d)});
      dialog.close();reset();
      if (draftKey) await EntryxFormDraft.clear(draftKey);
      if(document.body.classList.contains('mobile-shell-open')||S.agent!=='manager'){location.assign(result.url);return;}
      await loadMe();go('pchat',result.id);
    }catch(e){error=e.message;dupName='';}
    finally{sending=false;refresh();}
  }
  el('deal-upload').onclick=()=>source.click();
  el('new-deal-cancel').onclick=()=>dialog.close();
  dialog.onclose=()=>{if(chat)refresh();};
  form.oninput=()=>{EntryxValidation.clear(form);persist();refresh();};
  form.onsubmit=e=>{e.preventDefault();e.stopPropagation();create();};
  document.addEventListener('click',e=>{
    const b=e.target.closest('button,input');
    if(!b)return;
    if(b.matches('[data-sale-open]'))open();
    if(b.dataset.saleTz){
      tzAnswer=b.dataset.saleTz;
      if(tzAnswer==='no'){file=null;spec=null;picked=[];tzAnswer='';error='Файл не приложен: загрузите ТЗ заказчика или создайте сделку без него.';}
      persist();refresh();
    }
    if(b.dataset.saleCheck){checked=b.dataset.saleCheck;persist();refresh();}
    if(b.dataset.saleUp){const i=+b.dataset.saleUp;picked=[...picked];[picked[i-1],picked[i]]=[picked[i],picked[i-1]];readFiles();}
    if(b.matches('[data-sale-edit]'))open(true);
    if(b.matches('[data-sale-discard]') && !sending){
      if(!confirm('Удалить черновик сделки? Введённые данные и вложения будут очищены.'))return;
      reset();
      if (draftKey) EntryxFormDraft.clear(draftKey);
      EntryxValidation.clear(form);
      refresh();
      if(dialog.open) form.elements.name.focus();
      else {renderPhone();el('in-a')?.focus();}
      return;
    }
    if(b.matches('[data-sale-create]'))create();
    if(b.id==='q-today'&&S.agent==='manager'){go('achat');el('in-a')?.focus();}
  });
  reset();
  return {open,reset,html,message,clip};
})();
