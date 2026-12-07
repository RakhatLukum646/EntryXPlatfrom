const {test}=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');
function fixture(refresh=async()=>true){
  const listeners={},classes=new Set(),label={},timers=[];
  const indicator={style:{},querySelector:()=>label,classList:{add:(...xs)=>xs.forEach(x=>classes.add(x)),remove:(...xs)=>xs.forEach(x=>classes.delete(x)),toggle:(x,on)=>on?classes.add(x):classes.delete(x)}};
  const document={scrollingElement:{scrollTop:0},getElementById:()=>indicator,addEventListener:(name,handler)=>listeners[name]=handler};
  const window={scrollY:0,addEventListener:(name,handler)=>listeners['window:'+name]=handler};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/service-refresh.js'),'utf8'),{document,window,setTimeout:fn=>{timers.push(fn);return timers.length;},clearTimeout:()=>{}});
  let allowed=true,calls=0;
  window.installServiceRefresh({canRefresh:()=>allowed,refresh:()=>{calls++;return refresh();}});
  const touch=(x,y,blocked=false)=>({touches:[{clientX:x,clientY:y}],target:{closest:()=>blocked},cancelable:true,preventDefault(){this.prevented=true;}});
  return {listeners,indicator,label,document,timers,touch,calls:()=>calls,allow:value=>allowed=value};
}
test('downward pull at top refreshes exactly once and shows completion',async()=>{
  const f=fixture();f.listeners.touchstart(f.touch(20,20));f.listeners.touchmove(f.touch(20,180));
  assert.equal(f.label.textContent,'Отпустите, чтобы обновить');
  await f.listeners.touchend();await f.listeners.touchend();
  assert.equal(f.calls(),1);assert.equal(f.label.textContent,'Обновлено');
});
test('short, horizontal and upward gestures do not refresh',async()=>{
  for(const [x,y] of [[20,50],[200,50],[20,0]]){
    const f=fixture();f.listeners.touchstart(f.touch(20,20));f.listeners.touchmove(f.touch(x,y));await f.listeners.touchend();assert.equal(f.calls(),0);
  }
});
test('scrolled page, form controls and disabled refresh never start a pull',async()=>{
  for(const mode of ['scrolled','control','disabled']){
    const f=fixture();if(mode==='scrolled')f.document.scrollingElement.scrollTop=100;if(mode==='disabled')f.allow(false);
    f.listeners.touchstart(f.touch(20,20,mode==='control'));f.listeners.touchmove(f.touch(20,200));await f.listeners.touchend();assert.equal(f.calls(),0);
  }
});
test('cancel and second finger discard the gesture',async()=>{
  for(const mode of ['cancel','multitouch']){
    const f=fixture();f.listeners.touchstart(f.touch(20,20));f.listeners.touchmove(f.touch(20,180));
    if(mode==='cancel')f.listeners.touchcancel();else f.listeners.touchmove({...f.touch(20,200),touches:[{},{}]});
    await f.listeners.touchend();assert.equal(f.calls(),0);assert.equal(f.indicator.style.height,'0px');
  }
});
test('pending refresh prevents duplicate pulls',async()=>{
  let finish;const f=fixture(()=>new Promise(resolve=>finish=resolve));
  f.listeners.touchstart(f.touch(20,20));f.listeners.touchmove(f.touch(20,180));const pending=f.listeners.touchend();
  f.listeners.touchstart(f.touch(20,20));f.listeners.touchmove(f.touch(20,180));await f.listeners.touchend();
  assert.equal(f.calls(),1);finish(true);await pending;
});
test('failure is announced, indicator resets, and pull does not activate a card',async()=>{
  const f=fixture(async()=>false);f.listeners.touchstart(f.touch(20,20));f.listeners.touchmove(f.touch(20,180));await f.listeners.touchend();
  assert.equal(f.label.textContent,'Не удалось обновить');
  let prevented=false;f.listeners.click({preventDefault:()=>prevented=true,stopImmediatePropagation:()=>{}});assert.equal(prevented,true);
  f.timers.forEach(fn=>fn());assert.equal(f.indicator.style.height,'0px');
});
