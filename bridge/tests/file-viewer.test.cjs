const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {File, Blob} = require('node:buffer');
const source = require('node:fs').readFileSync(require.resolve('../static/file-viewer.js'), 'utf8');

async function view(navigator, {name = 'Монтаж.JPG', status = 200, redirected = false, sheets} = {}) {
  let click, download;
  const nodes = {};
  const select = {value:0, nextElementSibling:{}, replaceChildren(...options){this.options=options;}};
  if (sheets) nodes['.fv-body'] = {querySelector:()=>select};
  const root = {
    setAttribute(){}, appendChild(t){ nodes.toast = t.textContent; },
    querySelector(k){ return nodes[k] ??= {hidden:true, disabled:k.includes('save')}; }
  };
  const document = {
    head:{appendChild(){}}, body:{appendChild(){}}, addEventListener(){},
    createElement(tag){
      if (tag === 'div' && !root.className) return root;
      return {click(){ download = this.download; }, remove(){}};
    }
  };
  vm.runInNewContext(source, {
    document, navigator, File, URL, location:new URL('https://example.org/'), setTimeout(){},
    window:{addEventListener(_, fn){click = fn;}},
    Option:function(name,index){this.name=name;this.value=index;},
    fetch:async url => ({
      json:async()=>({sheets:url.endsWith('?preview=excel') ? sheets : []}),
      ok:status === 200, status, redirected,
      headers:{get:()=>"attachment; filename*=UTF-8''"+encodeURIComponent(name)},
      blob:async ()=>new Blob(['data'], {type:redirected?'text/html':'application/octet-stream'})
    })
  });
  const link = {closest:()=>null, hasAttribute:()=>false, getAttribute:()=>'/files/1'};
  click({target:{closest:()=>link}, preventDefault(){}, stopImmediatePropagation(){}});
  await new Promise(resolve=>setImmediate(resolve));
  return {nodes, select, share:root.querySelector('[data-fv="share"]'), save:root.querySelector('[data-fv="save"]'),
    download:()=>download, body:nodes['.fv-body'].innerHTML, close:()=>URL.revokeObjectURL(nodes['.fv-body'].innerHTML.match(/blob:[^"]+/)?.[0] || '')};
}

test('share the original photo as a file, preserve filename and bytes', async ()=>{
  let sent;
  const v=await view({canShare:p=>p.files[0].type==='image/jpeg',share:p=>{sent=p;}});
  assert.match(v.body, /<img/);
  assert.equal(v.share.hidden,false);
  await v.share.onclick();
  assert.equal(sent.url,undefined);
  assert.equal(sent.files[0].name,'Монтаж.JPG');
  assert.equal(await sent.files[0].text(),'data');
  v.close();
});

test('unsupported sharing keeps download and never substitutes a link', async ()=>{
  for(const canShare of [undefined,()=>false,()=>{throw Error();}]){
    const v=await view({canShare,share:()=>assert.fail()}, {name:'Договор.pdf'});
    assert.match(v.body, /iframe/);
    assert.equal(v.share.hidden,true);
    assert.equal(v.save.disabled,false);
    v.save.onclick();
    assert.equal(v.download(),'Договор.pdf');
    v.close();
  }
});

test('cancel silently, show failures and allow retry', async ()=>{
  let calls=0;
  const v=await view({canShare:()=>true,share:async()=>{throw {name:++calls===1?'AbortError':'NotAllowedError'};}});
  await Promise.all([v.share.onclick(),v.share.onclick()]);
  assert.equal(calls,1);
  assert.equal(v.nodes.toast,undefined);
  await v.share.onclick();
  assert.match(v.nodes.toast,/Скачать/);
  assert.equal(v.share.disabled,false);
  v.close();
});

test('missing document and login redirect cannot be shared or saved', async ()=>{
  for(const opts of [{status:404},{redirected:true}]){
    const v=await view({share(){}, canShare:()=>true},opts);
    assert.match(v.body,opts.redirected?/Войдите/:/не найден/);
    assert.equal(v.share.hidden,true);
    assert.equal(v.save.disabled,true);
  }
});

test('Excel preview switches sheets without changing the original download', async t=>{
  if (!source.includes('function showExcel(')) return t.skip('Excel preview is available on main');
  const sheets=[{name:'План',rows:[['<A>']]},{name:'Итог',rows:[['42']]}];
  const v=await view({}, {name:'Продажи.xlsx',sheets});
  assert.deepEqual(Array.from(v.select.options,o=>o.name),['План','Итог']);
  assert.match(v.select.nextElementSibling.innerHTML,/&lt;A&gt;/);
  v.select.value=1;
  v.select.onchange();
  assert.match(v.select.nextElementSibling.innerHTML,/>42</);
  v.save.onclick();
  assert.equal(v.download(),'Продажи.xlsx');
  v.close();
});
