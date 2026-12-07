/* Refresh only on a deliberate downward touch starting at the top of a list. */
window.installServiceRefresh = function({canRefresh, refresh}) {
  const indicator=document.getElementById('service-pull');
  const label=indicator.querySelector('[data-pull-label]');
  let gesture=null, loading=false, resetTimer=null, suppressClick=false;
  const top=()=>Math.max(0,document.scrollingElement?.scrollTop||window.scrollY||0);
  function reset(){gesture=null;indicator.style.height='0px';indicator.classList.remove('dragging','ready','loading');}
  document.addEventListener('touchstart',event=>{
    if(loading||!canRefresh()||top()>0||event.touches.length!==1||event.target.closest('input,textarea,select,video,[contenteditable],.service-filters,.service-head,.service-nav'))return;
    clearTimeout(resetTimer);
    const t=event.touches[0];gesture={x:t.clientX,y:t.clientY,distance:0};
  },{passive:true});
  document.addEventListener('touchmove',event=>{
    if(!gesture)return;
    if(event.touches.length!==1||!canRefresh()||top()>0){reset();return;}
    const t=event.touches[0],dy=t.clientY-gesture.y,dx=Math.abs(t.clientX-gesture.x);
    if(dy<=0||dx>Math.abs(dy)){reset();return;}
    if(dy<8)return;
    if(!event.cancelable){reset();return;}
    event.preventDefault();
    gesture.distance=Math.min(100,dy*.45);
    indicator.classList.add('dragging');indicator.style.height=gesture.distance+'px';
    indicator.classList.toggle('ready',gesture.distance>=60);
    label.textContent=gesture.distance>=60?'Отпустите, чтобы обновить':'Потяните вниз, чтобы обновить';
  },{passive:false});
  document.addEventListener('touchend',async()=>{
    if(!gesture)return;
    const distance=gesture.distance,ready=distance>=60&&canRefresh();gesture=null;
    if(distance>8){suppressClick=true;setTimeout(()=>{suppressClick=false;},350);}
    if(!ready){reset();return;}
    loading=true;indicator.classList.remove('dragging','ready');indicator.classList.add('loading');
    indicator.style.height='44px';label.textContent='Обновляю…';
    try{const ok=await refresh();label.textContent=ok===false?'Не удалось обновить':'Обновлено';}
    catch{label.textContent='Не удалось обновить';}
    finally{loading=false;indicator.classList.remove('loading');resetTimer=setTimeout(reset,900);}
  },{passive:true});
  document.addEventListener('click',event=>{if(suppressClick){event.preventDefault();event.stopImmediatePropagation();}},{capture:true});
  document.addEventListener('touchcancel',()=>{if(!loading)reset();},{passive:true});
  window.addEventListener('hashchange',()=>{if(!loading)reset();});
};
