'use strict';
const $=id=>document.getElementById(id), put=(id,s)=>$(id).textContent=s;
const el=(tag,s='',cls='')=>{let n=document.createElement(tag);n.textContent=s;n.className=cls;return n};
const button=(label,fn,cls='')=>{let b=el('button',label,cls);b.onclick=fn;return b};
const modes=['Success','Pending','Decline','Provider outage','Rate limit','Slow response','Reply lost after commit','Fail once, then recover','Duplicate callback'];
let state,id='wa/paystack',key,last,busy=false,prev='',generation=0;
const base=()=>location.origin+prefix+'/sim/'+id;
const format=x=>JSON.stringify(x,null,2);
function fresh(){
 $("lookup").replaceChildren();
 const d=state.providers[id], body=structuredClone(d.body);
 key='lab-'+crypto.randomUUID().slice(0,8);
 for(const k of ['reference','tx_ref','paymentReference','client_reference_id','metadata[reference]','transferId','idempotencyKey','request_id'])if(body[k])body[k]+='-'+key.slice(4);
 last=null;$('retry').disabled=true;put('key',key);$('body').value=format(body);$('body').readOnly=d.method==='GET';
 put('elapsed','');put('status','');put('reply',tr('Run a request to inspect the response.'));
}
function select(k){
 if(busy)return;
 id=k;const d=state.providers[id],group=Object.keys(state.providers).filter(x=>state.providers[x].app===d.app);
 $('apps').replaceChildren(...Object.entries(state.apps).map(([a,n])=>button(n,()=>select(Object.keys(state.providers).find(x=>x.startsWith(a+'/'))),a===d.app?'on':'')));
 put('providerCount',group.length+' '+tr('profiles'));
 $('providers').replaceChildren(...group.map((x,i)=>{const b=button(tr(state.providers[x].name),()=>select(x),id===x?'on':'');b.prepend(el('i',String(i+1).padStart(2,'0')));return b}));
 put('service',tr(d.name));put('kind',tr(d.kind==='scenario'?'Illustrative scenario':'Client fixture'));put('method',d.method);put('url',base()+d.path);put('src',d.source||d.path);
 $('case').replaceChildren(...state.modes.map((x,i)=>new Option(tr(modes[i]),x)));
 displayMode();fresh();
}
function displayMode(){$('case').value=state.settings[id];put('mode',$('case').selectedOptions[0].text)}
function render(){
 put('receiver',state.external?'Configured local receiver':tr('Local inbox only'));
 put('counts',state.callbacks.filter(c=>c.status!=='accepted').length+' '+tr('waiting')+' · '+state.accepted+' '+tr('accepted'));
 const items=state.callbacks.map(c=>{
  const n=el('div','','item');n.append(el('b',state.providers[c.provider].name),el('code',c.id),el('span',c.status+(c.duplicate?' ×2 delivery':''),c.status==='accepted'?'ok':'warn'),el('span',c.attempts+' '+tr('attempts'),'sub'),el('span','','grow'));
  const send=fail=>act(async()=>{let r=await post('deliver',{id:c.id,fail});put('receiver',c.id+' · HTTP '+r.status)});
  if(c.status!=='accepted')n.append(button(tr('Simulate 503'),()=>send(true)));
  n.append(button(c.status==='accepted'?tr('Redeliver'):c.status==='retry'?tr('Retry delivery'):tr('Deliver'),()=>send(false)));return n});
 $('callbacks').replaceChildren(...(items.length?items:[el('p',tr('Callbacks appear here when a provider emits an event.'),'empty')]));
 const logs=state.events.map(e=>{let n=el('div','','item');n.append(el('span',new Date(e.created*1000).toLocaleTimeString(lang,{timeZone:marketInfo.zone}),'sub'),el('b',e.provider),el('code',e.ref),el('span',e.scenario),el('span','','grow'),el('span',e.status+' · '+e.outcome,e.status<400?'ok':'warn'),el('span',e.duration+' ms','sub'));return n});
 $('events').replaceChildren(...(logs.length?logs:[el('p',tr('Waiting for a simulated request.'),'empty')]));
}
async function refresh(){
 const g=++generation,r=await fetch(prefix+'/api/state');if(!r.ok)throw Error('Unable to read session');
 const s=await r.json();if(g!==generation)return;
 put('where',tr('Local session'));const text=JSON.stringify(s);if(text===prev)return;
 prev=text;const init=!state;state=s;if(init){
 const app=new URLSearchParams(location.search).get('app')||'bank';
 const ids=Object.keys(s.providers).filter(k=>k.startsWith(app+'/'));
 select(ids.find(k=>s.providers[k].kind==='scenario'&&!['notification','tax-receipt','identity','wallet'].includes(s.providers[k].operation))||ids[0]||Object.keys(s.providers)[0]);
 }else displayMode();render();
}
async function act(fn){
 if(busy)return;busy=true;$('market').disabled=$('language').disabled=true;generation++;$('case').disabled=true;$('run').disabled=true;$('retry').disabled=true;$('body').disabled=true;
 try{await fn();await refresh()}catch(e){put('status',tr('Check request'));put('reply',e.message)}
 finally{busy=false;$('market').disabled=$('language').disabled=false;$('case').disabled=false;$('run').disabled=false;$('retry').disabled=!last;$('body').disabled=false}
}
const post=(route,data)=>fetch(prefix+'/api/'+route,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
function send(retry){
 act(async()=>{
 const d=state.providers[id];
 if(!retry){let payload=JSON.parse($('body').value);if(last){key='lab-'+crypto.randomUUID().slice(0,8);put('key',key)}
 last={method:d.method,headers:{...d.headers,'Content-Type':'application/json','Idempotency-Key':key},body:d.method==='GET'?undefined:JSON.stringify(payload)}}
 else if(last.body)$('body').value=format(JSON.parse(last.body));
 $("lookup").replaceChildren();
 put('status',tr('Sending…'));const t=performance.now(),r=await fetch(base()+d.path,last),v=await r.json();
 put('status','HTTP '+r.status+' · '+(r.headers.get('X-Simulation-Result')||'error'));$('status').className=r.ok?'ok':'warn';
 put('reply',format(v));$('reply').scrollTop=0;put('elapsed',Math.round(performance.now()-t)+' ms · '+(r.headers.get('X-Simulation-Ref')||''));
 if(r.ok)followup(v);
 });
}
$('run').onclick=()=>send(false);$('retry').onclick=()=>send(true);$('fresh').onclick=()=>{if(!busy)fresh()};
$('case').onchange=()=>act(async()=>{if(!(await post('config',{id,mode:$('case').value})).ok)throw Error('Profile update failed')});
$('copy').onclick=async()=>{try{await navigator.clipboard.writeText(base());put('copy',tr('Copied'))}catch{put('copy',base())}setTimeout(()=>put('copy',tr('Copy base URL')),1500)};
$('reset').onclick=()=>{if(!busy)$('clear').showModal()};$('cancel').onclick=()=>$('clear').close();
$('erase').onclick=()=>act(async()=>{if(!(await post('clear',{confirm:'CLEAR SIMULATION'})).ok)throw Error('Clear failed');fresh();$('clear').close()});
$('export').onclick=()=>{const a=el('a');a.download=marketCode+'-simulation-trace.json';a.href=URL.createObjectURL(new Blob([format({simulation:true,market:marketCode,events:state.events,callbacks:state.callbacks})],{type:'application/json'}));a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)};
function poll(){if(!busy)refresh().catch(()=>put('where',tr('Disconnected')))}
setup().then(()=>{poll();setInterval(poll,3000)}).catch(e=>put('reply',e.message));
function followup(v){
 const enc=encodeURIComponent,b=JSON.parse(last.body||'{}');
 const checks={
  'wa/paystack':'/transaction/verify/'+enc(b.reference),
  'wa/flutterwave':'/v3/transactions/verify_by_reference?tx_ref='+enc(b.tx_ref),
  'wa/stripe':'/v1/checkout/sessions?client_reference_id='+enc(b.client_reference_id),
  'wa/monnify':'/api/v2/transactions/'+enc(b.paymentReference),
  'ins/paystack':'/transaction/verify/'+enc(b.reference),
  'ins/stripe':v.id&&'/v1/checkout/sessions/'+enc(v.id),
  'pay/stripe':v.id&&'/v1/payment_intents/'+enc(v.id),
  'bank/nip':v.sessionId&&'/v1/nip/tsq?sessionId='+enc(v.sessionId),
  'bank/rails':'/v1/rails/status'
 };
 const check=(label,path)=>button(label,()=>act(async()=>{
  const r=await fetch(base()+path,{headers:state.providers[id].headers||{}});
  put('reply',format(await r.json()));$('reply').scrollTop=0;
  put('status','GET · HTTP '+r.status);$('status').className=r.ok?'ok':'warn';put('elapsed',path);
 }));
 if(state.providers[id].kind==='scenario'&&v.reference)$('lookup').append(check(tr('Check status'),'/demo/estado/'+enc(v.reference)));
 if(checks[id])$('lookup').append(check('Check status',checks[id]));
 if(id==='bank/nip')$('lookup').append(check('View settlements','/v1/nip/settlements'));
}
