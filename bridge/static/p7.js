(()=>{
const el=(tag,text)=>{let x=document.createElement(tag);x.textContent=text??'';return x};
const style=el('style','.p7{font:14px/1.45 system-ui;color:#232634;background:white;padding:14px;border:1px solid #dedfe5;border-radius:16px;display:block;margin:14px 0;overflow-wrap:anywhere}.p7>div{border-top:1px solid #eee;padding:9px 0}.p7 b{display:block}.p7 details{font-size:13px;margin:6px 0}.p7 summary{cursor:pointer}.p7 button{background:#eef2ff;color:#274ab7;font:inherit;border-radius:9px;padding:7px 11px;border:0;margin-top:7px;cursor:pointer}.p7 small{display:block;color:#696e80}.p7 .advisory{color:#875700;font-weight:600}');
document.head.append(style);
window.p7Block=(id,agent,step,hasSaved=false)=>{let x=el('section','Проверка ИИ…');x.className='p7';x.hidden=true;Object.assign(x.dataset,{id,agent,step,saved:String(hasSaved)});return x.outerHTML};
style.textContent += '.p7[hidden]{display:none}';
const cache=new Map(), refs=new WeakMap();let seq=0;
const stepLabel=step=>({'П7/1':'Договор на согласование','П7/2':'Финансовое согласование','П7/3':'Операционное согласование',
 'П7/4':'Проверка реквизитов','П7/5':'Юридическое согласование','П7/6':'Передача в закуп'})[step]||'Согласование договора';
function render(x,d){
 const n=Number(d.step.slice(-1)),f=d.facts;
 const reviewDetails=el('details');
 reviewDetails.append(el('summary','На что обратить внимание: '+d.rows.filter(row=>row.state==='red'||row.state==='yellow').length));
 x.replaceChildren(reviewDetails);
 if(n===2||n===4||n===5)reviewDetails.append(el('p',f.finance),el('small','НДС '+(f.vat||'не найден')));
 for(let r of [...d.rows].sort((a,b)=>Number(b.state==='red')-Number(a.state==='red'))){
  if(r.state==='green'&&!r.accepted)continue;
  if(({2:[4,7],3:[1,2,3],4:[9],6:[6,7,8,11]})[n]&&!({2:[4,7],3:[1,2,3],4:[9],6:[6,7,8,11]})[n].includes(r.n)&&!r.accepted&&r.state!=='red')continue;
  const titleText = r.n===7&&r.state==='red' ? 'Суммы не сходятся' : r.n===1&&r.state==='yellow' ? 'Срок не найден' : r.title;
  const line=el('div'),title=el('b',titleText);
  title.style.color=({red:'#ba3027',yellow:'#996000',green:'#087648',accepted:'#666'})[r.state];
  line.append(title,el('span',r.reason));
  if(r.quotes.length){const q=el('details');q.append(el('summary','Основание'));for(let l of r.quotes)q.append(el('p',l));line.append(q)}
  if(r.accepted)line.append(el('small','Риск принят · '+r.accepted.actor+' · '+new Date(r.accepted.at).toLocaleString('ru')+' · '+r.accepted.reason))
  else if(r.can){
   const b=el('button',r.n===10?'Номер новый, так и задумано':'Принимаю риск');b.type='button';
   b.onclick=()=>{let reason=r.n===10?'Номер новый, так и задумано':prompt('Причина принятия риска (от 10 символов)');if(!reason)return;if(reason.trim().length<10)return alert('Укажите причину от 10 символов');review(x,{n:r.n,reason,fingerprint:d.fingerprint})};line.append(b)
  }
  reviewDetails.append(line)
 }
 const evidence=el('details');evidence.append(el('summary','Извлечённые данные и цитаты'));
 for(const v of new Set(Object.values(f.evidence||{})))evidence.append(el('p',v));
 for(const p of f.positions||[])evidence.append(el('p',p.quote));
 reviewDetails.append(evidence);
 if(n===1){
  let label=el('label','Приложения и графики одним файлом'),input=el('input');
  input.type='file';input.onchange=()=>{if(input.files[0])review(x,null,false,input.files[0])};label.append(input);reviewDetails.append(label)
 }
 if(d.refer){
  const b=el('button',d.referred?'Передано юристу · обновить решение':'Запросить решение юриста');b.type='button';b.onclick=()=>review(x,null,!d.referred);reviewDetails.append(b)
 }
 if(Object.keys(d.retained||{}).length)reviewDetails.append(el('p','Договор изменён после вашего согласования. Сохранены согласования: '+Object.keys(d.retained).join(', ')));
 if(d.history.length||d.versions.length){let det=el('details');det.append(el('summary','История согласований и проверок'));
 for(let a of d.history)det.append(el('p',[stepLabel(a.step),a.actor,new Date(a.at).toLocaleString('ru'),a.label].join(' · ')));
 for(let a of d.versions)det.append(el('small',stepLabel(a.step)+' · '+new Date(a.at).toLocaleString('ru')+' · '+(a.issues.join(', ')||'Без блокировок')));reviewDetails.append(det)}
 if(d.blocked.length){
  const note=el('p','Проверка носит рекомендательный характер. Проверьте отмеченные пункты.');
  for(const reason of d.blocked){
   if(!d.rows.some(row=>row.title===reason))note.append(' '+reason);
  }
  note.className='advisory';
  if(['П7/1','П7/5','П7/6'].includes(d.step))
   note.append(' Можно исправить документы или отправить их и подтвердить продолжение с замечаниями.');
  reviewDetails.append(note)
 }
}
window.p7Render=render;
async function review(x,decision,refer,annex){
 if(!x.isConnected)return;
 const {id,agent,step}=x.dataset,box=x.closest('[data-activity],[data-task]')||x.parentElement;
 // The answer endpoint requests confirmation for findings. Leave button state to the task form.
 const fields={},inputs={};
 for(let k of ['salesContractRegistry','paymentDays','ourCompany']){
  let input=box.querySelector('[data-field="'+k+'"],[data-k="fld:'+id+':'+k+'"]');
  if(input){fields[k]=input.value;inputs[k]=input}
 }
 const chat=typeof S!=='undefined'&&S.slots;
 let files=chat?Object.entries(S.slots[id]||{}):Array.from(box.querySelectorAll('input[data-kind]'),i=>[i.dataset.kind,i.files[0]]);
 files=files.filter(([k,f])=>f&&['sales_contract_draft','sales_spec_draft','sales_our_signed','contract','spec'].includes(k));
 const required=({'П7/1':['sales_contract_draft','sales_spec_draft'],'П7/5':['sales_our_signed'],'П7/6':['contract','spec']})[step];
 const missing=required?.some(kind=>!files.some(([selected])=>selected===kind));
 x.hidden=Boolean(missing&&!decision&&!annex&&x.dataset.saved!=='true');
 if(x.hidden)return;
 let token=JSON.stringify([id,fields,...files.map(([k,f])=>[k,refs.get(f)||refs.set(f,++seq).get(f)])]);
 const draw=d=>{
  render(x,d);
  for(let [k,i] of Object.entries(inputs)){
   let value=d.facts[k==='salesContractRegistry'?'customerContractNumber':k];
   if(value&&!i.value){i.value=value;if(chat)S.draft[i.dataset.k]=value}
   if(k==='paymentDays'&&value&&String(value)!==i.value)x.append(el('p','Срок оплаты по договору '+value+' дн. Проверьте поле.'))
  }
 };
 if(!decision&&refer===undefined&&cache.has(token))return draw(cache.get(token));
 x.textContent='Проверка ИИ…';x._token=token;
 try{
  const body={agent,task_id:id,fields,decision,refer,annex:annex?await (chat?readB64(annex):fileData(annex,'p7_annex')):undefined,files:await Promise.all(files.map(async([kind,f])=>({...await (chat?readB64(f):fileData(f,kind)),kind})))};
  let r;
  for(let attempt=0;attempt<2;attempt++){
   try{r=await fetch('/api/p7/review',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});if(r.status<500||decision||annex||refer)break}catch(e){if(attempt||decision)throw e}
  }
  const d=await r.json();if(!r.ok)throw Error(d.detail||'Не удалось проверить документ');
  if(!x.isConnected||token!==x._token)return;
  if(decision)cache.clear();
  if(files.length&&['П7/5','П7/6'].includes(step)&&d.rows[5].state==='yellow'&&(x._tries=(x._tries||0)+1)<20)setTimeout(()=>review(x),3000);
  else cache.set(token,d);
  draw(d)
 }catch(e){if(x._token!==token)return;x.textContent=e.message+' ';let b=el('button','Повторить проверку');b.type='button';b.onclick=()=>review(x);x.append(b)}
}
const scan=()=>document.querySelectorAll('.p7:not([data-init])').forEach(x=>{x.dataset.init=1;review(x)});
new MutationObserver(scan).observe(document.body,{childList:true,subtree:true});scan();
document.addEventListener('change',e=>{if(e.target.matches('[data-kind],[data-field],[data-k]')){let x=e.target.closest('[data-task],[data-activity]')?.querySelector('.p7');if(x)review(x)}});
})();
