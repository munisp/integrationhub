'use strict';
const $=id=>document.getElementById(id),v=id=>$(id).value,put=(id,t)=>$(id).textContent=t;
const clientNames={wa:'whatsappCommerce',pay:'Paygate',ins:'NextGen Insurance',bank:'CoreBanking'};
const node=(tag,text,cls='')=>{const n=document.createElement(tag);n.textContent=text;n.className=cls;return n};
const tag=t=>node('span',t,'tag '+(['failed','revoked','expired','offline','mismatch'].includes(t)?'bad':['pending','reversed'].includes(t)?'warn':''));
const newRef=()=>$('ref').value='DEMO-'+crypto.randomUUID().slice(0,8).toUpperCase();
const notify=(s,bad=false)=>{put('message',s);$('message').className=bad?'error':''};
const action=(label,fn)=>{const b=node('button',label);b.type='button';b.onclick=fn;return b};
const group=(...kids)=>{const h=node('div','');h.append(...kids);return h};
function table(id,headers,rows,empty='No entries yet.'){
 const n=$(id);n.replaceChildren();
 if(!rows.length){n.append(node('div',empty,'empty'));return}
 const w=node('div','','scroll'),t=document.createElement('table'),top=t.createTHead().insertRow(),body=t.createTBody();
 for(const h of headers)top.append(node('th',h));
 for(const cols of rows){const r=body.insertRow();for(const c of cols)r.insertCell().append(c??'—')}
 w.append(t);n.append(w)
}
function menu(id,items){
 const old=v(id);$(id).replaceChildren(...items.map(([k,n])=>new Option(n,k)));
 if(items.some(([k])=>k===old))$(id).value=old
}
let s,busy=false,formatter,locale='en';
const money=x=>x==null?'—':formatter.format(x/10**s.digits);
function minor(id){
 const raw=v(id),[whole,part='']=raw.split('.');
 const amount=Number(whole+part.padEnd(s.digits,'0'));
 if(!/^\d+(\.\d+)?$/.test(raw)||part.length>s.digits||!Number.isSafeInteger(amount)||amount<=0)throw Error('Use a positive amount with up to '+s.digits+' decimal places.');
 return amount
}
const account=a=>[a.id,a.name+' · '+a.id+' · '+money(a.available)];
function targets(){
 const from=s.accounts.find(x=>x.id===v('source'));
 menu('target',s.accounts.filter(a=>a.bank!==from?.bank).map(account));
}
const resolve=(ref,outcome)=>run('resolve',{ref,outcome});
function controls(t){
 if(t.status==='pending'&&t.fault==='unknown')return group(action('Confirm credit',()=>resolve(t.ref,'credited')),action('Confirm failure',()=>resolve(t.ref,'failed')));
 if(t.status==='credited'&&!t.settled)return action('Reverse',()=>run('reverse',{ref:t.ref}));
 return t.settled?'Settled':t.status==='pending'?'Due at '+t.due+' min':'—'
}
function draw(snapshot){
 const init=!s;s=snapshot;
 if(init){
  formatter=new Intl.NumberFormat(locale,{style:'currency',currency:s.currency,currencyDisplay:'code',minimumFractionDigits:s.digits,maximumFractionDigits:s.digits});
  for(const id of ['amount','opening','funding']){
   $(id).min=$(id).step=s.digits?'0.01':'1';$(id).value=id==='amount'?'100':'1000'
  }
  $('cash').querySelector('span').textContent='Amount in '+s.currency;
  newRef();
 }
 put('rail',s.market+' · '+s.currency+' · '+s.rail);
 put('unitLabel','Reference, amount in '+s.currency+' '+(s.digits?'hundredths':'whole units'));
 put('schedule',s.window?'Next window · minute '+s.window:s.last_window?'Minute '+s.last_window.minute+' · '+s.last_window.status:'No scheduled window');
 table('amendments',['Reference','Prior','Corrected','Minute'],s.amendments.map(a=>[a.ref,money(a.prior),money(a.corrected),a.minute]));
 put('clock','Virtual clock · '+s.clock+' min');
 const r=s.reconciliation;
 const tiles=[['Available funds',money(s.accounts.reduce((a,b)=>a+b.available,0))],['Accounts',s.accounts.length+' across '+s.banks.length+' banks'],['Funds held',money(s.accounts.reduce((a,b)=>a+b.held,0))],['Reconciliation',r.status.toUpperCase()]];
 $('metrics').replaceChildren(...tiles.map(([k,t])=>group(node('small',k),node('strong',t))));
 for(const id of ['institution','reserveBank'])menu(id,s.banks.map(b=>[b.id,b.name]));
 for(const id of ['source','account'])menu(id,s.accounts.map(account));
 targets();menu('fault',s.faults.map(k=>[k,k.replaceAll('-',' ')]));
 table('balances',['Customer','Bank','Balance','Held','Available'],s.accounts.map(a=>[a.name+' · '+a.id,a.bank,money(a.balance),money(a.held),money(a.available)]));
 table('events',['Reference','Route','Amount','State','Action'],s.transfers.map(t=>[t.ref,t.source+' → '+t.target,money(t.amount),tag(t.status),controls(t)]),'Submit a transfer to follow its progress here.');
 const banks=s.banks.map(b=>[b.id+' · '+b.name,tag(b.online?'online':'offline'),money(b.reserves),money(b.position)]);
 table('institutions',['Institution','State','Reserves','Net position','Action'],banks.map((b,i)=>[...b,action(s.banks[i].online?'Take offline':'Restore',()=>run('availability',{bank:s.banks[i].id,online:!s.banks[i].online}))]));
 table('positions',['Institution','State','Reserves','Net position'],banks.map((b,i)=>[b[0],tag(s.banks[i].online?'online':'offline'),...b.slice(2)]));
 table('batches',['Batch','Transfers','Net by bank'],s.settlements.map(b=>[b.id,b.count,Object.entries(b.net).map(([k,n])=>k+' '+money(n)).join('   ·   ')]));
 table('journal',['Reference','Bank','Type','Debit','Credit','Amount'],s.journal.map(j=>[j.ref,j.bank,j.kind,j.debit,j.credit,money(j.amount)]));
 put('summary',r.matched+' matched · '+r.pending+' pending · '+r.issues.length+' exceptions');
 table('issues',['Reference','Exception','Expected','Observed','Action'],r.issues.map(i=>[i.ref,i.kind,money(i.expected),money(i.actual),action('Repair',()=>run('repair',{ref:i.ref}))]),'No discrepancies reported.');
 table('grants',['Account','Client','Scope','Expires','Status','Action'],s.grants.map(g=>[g.account,clientNames[g.client],g.scope,g.expires+' min',tag(g.status),group(action('Read',()=>run('read',{id:g.id,client:g.client,scope:g.scope})),...(g.status==='active'?[action('Revoke',()=>run('revoke',{id:g.id}))]:[]))]));
}
async function run(name,body={}){
 if(busy)return;
 $('compared').hidden=true;busy=true;document.querySelector('main').inert=true;
 $('result').hidden=true;put('result','');notify('Working…');
 try{
  if(typeof body==='function')body=body();
  const state=name==='state',clear=name==='clear';
  const response=await fetch(clear?'api/clear':'finance/'+name,state?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const data=await response.json();
  if(!response.ok)throw Error(data.error||'Request rejected');
  if(name==='compare'){put('compared',JSON.stringify(data.result,null,2));$('compared').hidden=false}
  else if(name==='read'){put('result',JSON.stringify(data.result,null,2));$('result').hidden=false}
  else if(clear){$('lines').value='';$('compared').hidden=true;put('compared','');const r=await fetch('finance/state');if(!r.ok)throw Error('Reset applied. Reload to refresh.');s=null;draw(await r.json())}
  else draw(state?data:data.state);
  notify(name==='state'?'Market loaded':name==='transfer'?'Submission · '+(data.result?.outcome||data.result?.status||'recorded'):name==='reconcile'?'Comparison · '+s.reconciliation.status:'Completed · '+name)
 }catch(e){notify(e.message,true)}
 finally{document.querySelector('main').inert=false;busy=false}
}
const form=(id,name,payload)=>$(id).onsubmit=e=>{e.preventDefault();run(name,payload)};
form('transfer','transfer',()=>({ref:v('ref'),source:v('source'),target:v('target'),amount:minor('amount'),fault:v('fault'),gross:v('gross')==='gross'}));
form('openAccount','account',()=>({bank:v('institution'),amount:minor('opening'),name:v('customer')}));
form('reserve','liquidity',()=>({bank:v('reserveBank'),amount:minor('funding')}));
form('consent','consent',()=>({account:v('account'),client:v('client'),scope:v('scope'),minutes:Number(v('minutes'))}));
$('newRef').onclick=newRef;$('source').onchange=targets;
$('reset').onclick=()=>$('confirm').showModal();$('cancel').onclick=()=>$('confirm').close();
$('erase').onclick=()=>{$('confirm').close();run('clear',{confirm:'CLEAR SIMULATION'})};
$('tick').onclick=()=>run('tick',{minutes:2});$('refresh').onclick=()=>run('state');
for(const id of ['recover','settle','reconcile'])$(id).onclick=()=>run(id);
for(const b of document.querySelectorAll('#tabs button'))b.onclick=()=>{
 for(const x of document.querySelectorAll('#tabs button'))x.classList.toggle('active',x===b);
 for(const t of document.querySelectorAll('section'))t.hidden=t.id!==b.dataset.tab;
 $('result').hidden=true;put('result','');
};
async function setup(){
 const r=await fetch('/api/markets');const {markets}=await r.json();
 const code=location.pathname.split('/')[2];const m=markets[code];
 menu('market',Object.entries(markets).filter(([k])=>k!=='LAB').map(([k,x])=>[k,x.name+' · '+x.currency]));$('market').value=code;
 $('market').onchange=()=>location.assign('/m/'+v('market')+'/finance');
 menu('client',Object.entries(clientNames));
 document.documentElement.lang='en';
 locale=m.languages[0]+'-'+code;
 await run('state');
}
setup().catch(e=>notify(e.message,true));

$('window').onclick=()=>run('schedule',{minutes:2});
form('compareForm','compare',()=>({currency:s.currency,rows:v('lines').trim().split(/\r?\n/).map(line=>{
 const pair=line.split(',').map(x=>x.trim());if(pair.length!==2||!/^\d+$/.test(pair[1]))throw Error('Expected DEMO-reference,integer');
 return {ref:pair[0],amount:Number(pair[1])}
})}));
