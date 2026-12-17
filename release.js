'use strict';
const $=id=>document.getElementById(id);
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let data=null,selectedGate=null,filter='all',busy=false,installPrompt=null,toastTimer;
const statusName={blocked:'Blocked',running:'Executing',review:'Review',accepted:'Accepted',accepted_demo:'Demo accepted',rejected:'Rejected',expired:'Expired'};
const executorFor=gate=>({external:'external_partner',clinical:'security_reviewer',governance:'security_reviewer',operations:gate.id==='capacity_5000'?'load_runner':'recovery_runner',security:'github_actions',supply:'supply_chain'}[gate.group]);
function toast(message){$('toast').textContent=message;$('toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('toast').hidden=true,4500)}
async function call(path,body){
 const response=await fetch(path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
 const result=await response.json().catch(()=>({}));
 if(!response.ok)throw Error(result.error||'Release service returned HTTP '+response.status);
 return result;
}
function short(value,n=18){return value.length>n?value.slice(0,n)+'…':value}
function setText(id,value,title){$(id).textContent=value;if(title)$(id).title=title}
function renderShell(){
 const r=data.release,s=data.summary;
 if($('releaseSelect').value!==r.id)$('releaseSelect').value=r.id;
 $('modeBanner').className='mode-banner'+(r.synthetic?'':' production');
 $('modeBanner').innerHTML=r.synthetic?'<strong>REHEARSAL / NO PRODUCTION CREDIT</strong><span>Self-asserted demo reviews exercise the workflow only. They cannot satisfy a real external release gate.</span>':'<strong>REAL TARGET / SIGNED REVIEW REQUIRED</strong><span>Evidence must come from a real external HTTPS source. Reviewers authenticate with HMAC-SHA256, scoped keys, timestamps, and one-time nonces.</span>';
 setText('targetCommit',short(r.commit,22),r.commit);setText('targetImage',short(r.image,42),r.image);setText('targetUrl',short(r.target,36),r.target);setText('targetOwner',r.owner);
 setText('sumBlocked',s.blocked);setText('sumRunning',s.running);setText('sumReview',s.review);setText('sumComplete',s.complete+' / '+s.total);
 setText('releaseState',r.synthetic?(s.evidence_complete?'REHEARSAL COMPLETE':'BLOCKED'):(s.production_ready?'EVIDENCE COMPLETE':'BLOCKED'));
 setText('auditState',data.audit_verified?'Audit chain verified · '+data.audit.length+' visible events':'Audit chain verification failed');
 $('auditState').style.color=data.audit_verified?'':'#feaa90';
}
function renderReleases(){
 const select=$('releaseSelect'),chosen=data.release.id;
 select.replaceChildren(...data.releases.map(r=>new Option((r.synthetic?'[Rehearsal] ':'[Target] ')+r.project+' / '+r.name+' · '+r.complete+'/'+r.total,r.id)));
 select.value=chosen;
}
function renderGates(){
 const query=$('gateSearch').value.trim().toLowerCase();
 const rows=data.gates.filter(g=>(filter==='all'||filter==='complete'&&['accepted','accepted_demo'].includes(g.status)||filter==='blocked'&&['blocked','rejected','expired'].includes(g.status)||filter===g.status)&&(!query||[g.name,g.group_name,g.scope,g.id].join(' ').toLowerCase().includes(query)));
 $('gateCount').textContent=rows.length+' / '+data.gates.length+' dependencies';
 $('gateRows').innerHTML=rows.map(g=>{
  const latest=g.latest_evidence?g.latest_evidence.status.replaceAll('_',' ')+' · '+new Date(g.latest_evidence.created*1000).toLocaleString():g.latest_attempt?g.latest_attempt.run_reference:'No external attempt';
  return '<button class="gate-row '+(selectedGate===g.id?'selected':'')+'" data-gate="'+esc(g.id)+'" aria-pressed="'+String(selectedGate===g.id)+'"><span><b class="gate-name">'+esc(g.name)+'</b><small class="gate-group">'+esc(g.group_name)+'</small></span><span class="gate-scope">'+esc(g.scope)+'</span><span class="gate-status '+esc(g.status)+'">'+esc(statusName[g.status])+'</span><span class="gate-activity">'+esc(latest)+'</span></button>';
 }).join('')||'<p class="empty-row">No dependencies match this view.</p>';
 for(const button of $('gateRows').querySelectorAll('[data-gate]'))button.onclick=()=>{selectedGate=button.dataset.gate;renderGates();renderInspector();if(innerWidth<1200)$('inspector').scrollIntoView({behavior:'smooth',block:'start'})};
}
function evidenceSummary(e){
 if(!e)return '';
 return '<div class="inspector-section"><h3>Latest evidence</h3><div class="attempt-meta"><div><span>STATUS</span><code>'+esc(e.status)+'</code></div><div><span>OBSERVED</span><code>'+esc(e.observed_at)+'</code></div><div><span>ARTIFACT</span><code title="'+esc(e.artifact_sha256)+'">'+esc(short(e.artifact_sha256,20))+'</code></div><div><span>EXPIRES</span><code>'+esc(e.expires_at)+'</code></div></div><p>Submitted by '+esc(e.submitter)+' · <a href="'+esc(e.source_uri)+'" rel="noopener noreferrer" target="_blank">external source</a></p>'+(e.reviews.length?'<p class="review-note">'+esc(e.reviews.at(-1).reviewer)+' · '+esc(e.reviews.at(-1).verification)+'<br>'+esc(e.reviews.at(-1).reason)+'</p>':'')+'</div>';
}
function renderInspector(){
 const g=data.gates.find(x=>x.id===selectedGate);
 if(!g){$('inspector').innerHTML='<div class="inspector-empty"><span>INSPECTOR</span><h2>Select a release gate</h2><p>Start an external attempt, submit gate-specific evidence, and route it to an independent reviewer.</p></div>';return}
 const e=g.latest_evidence,a=g.latest_attempt;
 let html='<div class="inspector-head"><span class="gate-status '+esc(g.status)+'">'+esc(statusName[g.status])+'</span><h2>'+esc(g.name)+'</h2><p>'+esc(g.group_name)+' · Approval scope <b>'+esc(g.scope)+'</b></p></div>';
 html+='<div class="inspector-section"><h3>Acceptance contract</h3><ul>'+g.requirements.map(r=>'<li>'+esc(r)+'</li>').join('')+'</ul><p>Evidence expires '+esc(g.max_age_days)+' days after observation. Target fields cannot be edited after registration.</p></div>';
 html+=evidenceSummary(e);
 if(e&&e.status==='pending'){
  html+='<div class="inspector-section"><h3>Independent decision</h3>';
  if(data.authenticated_review_required){
   const body=JSON.stringify({evidence_id:e.id,decision:'accept',reviewer:'configured.reviewer',reason:'Replace with the independent verification rationale.'},null,2);
   html+='<p>This real target intentionally has no browser-side reviewer secret. The external reviewer must sign the exact request body.</p><p class="api-instruction">POST /release/api/review<br>X-Reviewer-Id / Timestamp / Nonce / Signature</p><div class="short"><label>Signed request body</label><textarea readonly>'+esc(body)+'</textarea></div>';
  }else{
   html+='<form id="reviewForm"><label for="reviewer">Rehearsal reviewer</label><select id="reviewer" name="reviewer">'+data.reviewers.map(r=>'<option value="'+esc(r.id)+'">'+esc(r.display_name)+'</option>').join('')+'</select><label for="reviewReason">Independent verification rationale</label><textarea id="reviewReason" name="reason" class="short" minlength="5" maxlength="2000" required>Independently inspected the rehearsal source artifact and confirmed every gate criterion.</textarea><p>Demo acceptance is recorded as unauthenticated rehearsal evidence and has no production credit.</p><button class="primary" type="submit" value="accept">Accept rehearsal evidence</button><button type="submit" value="reject">Reject evidence</button><p class="form-status" role="alert"></p></form>';
  }
  html+='</div>';
 }else if(a&&a.status==='running'){
  html+='<div class="inspector-section"><h3>Submit external evidence</h3><div class="attempt-meta"><div><span>ATTEMPT</span><code>'+esc(short(a.id,16))+'</code></div><div><span>EXECUTOR</span><code>'+esc(a.executor)+'</code></div><div><span>RUN</span><code>'+esc(a.run_reference)+'</code></div><div><span>MODE</span><code>'+esc(a.mode)+'</code></div></div><form id="evidenceForm"><label for="submitter">External submitter</label><input id="submitter" name="submitter" value="'+esc(a.operator)+'" minlength="3" maxlength="120" required><label for="sourceUri">External HTTPS artifact</label><input id="sourceUri" name="source_uri" type="url" value="'+esc(g.example.source_uri)+'" maxlength="1000" required><label for="artifactDigest">Artifact SHA-256</label><input id="artifactDigest" name="artifact_sha256" value="'+esc(g.example.artifact_sha256)+'" pattern="[0-9a-f]{64}" minlength="64" maxlength="64" required><label for="observedAt">Observed at · ISO timestamp with timezone</label><input id="observedAt" name="observed_at" value="'+esc(g.example.observed_at)+'" required><label for="facts">Gate-specific observed facts · JSON</label><textarea id="facts" name="facts" required>'+esc(JSON.stringify(g.example.facts,null,2))+'</textarea><p>Prefilled values are a structural rehearsal example, never proof of execution. Replace them with actual observed results.</p><button class="primary" type="submit">Validate &amp; submit evidence</button><p class="form-status" role="alert"></p></form></div>';
 }else{
  const reference='RUN-'+g.id.toUpperCase().replaceAll('_','-')+'-'+crypto.randomUUID().slice(0,8);
  html+='<div class="inspector-section"><h3>'+(e?'Start replacement attempt':'Start external attempt')+'</h3><p>Register the executor and immutable external run reference before submitting evidence.</p><form id="attemptForm"><label for="operator">Responsible operator</label><input id="operator" name="operator" value="external.executor" minlength="3" maxlength="120" required><label for="executor">Executor type</label><select id="executor" name="executor">'+['external_partner','github_actions','load_runner','recovery_runner','security_reviewer','supply_chain','manual'].map(x=>'<option '+(executorFor(g)===x?'selected':'')+'>'+x+'</option>').join('')+'</select><label for="runReference">External run reference</label><input id="runReference" name="run_reference" value="'+esc(reference)+'" minlength="3" maxlength="160" required><button class="primary" type="submit">Register execution attempt</button><p class="form-status" role="alert"></p></form></div>';
 }
 $('inspector').innerHTML=html;
 if($('attemptForm'))$('attemptForm').onsubmit=startAttempt;
 if($('evidenceForm'))$('evidenceForm').onsubmit=submitEvidence;
 if($('reviewForm'))$('reviewForm').onsubmit=reviewEvidence;
}
function renderAudit(){
 $('auditTimeline').innerHTML=data.audit.slice(0,30).map(a=>'<div class="audit-row"><span class="audit-seq">'+esc(String(a.seq).padStart(4,'0'))+'</span><span class="audit-time">'+esc(new Date(a.created*1000).toLocaleString())+'</span><span class="audit-action">'+esc(a.action)+'</span><span class="audit-detail">'+esc(a.actor)+' · '+esc(a.subject)+' · '+esc(JSON.stringify(a.body))+'</span></div>').join('')||'<p class="empty-row">No coordination events.</p>';
}
function render(){renderReleases();renderShell();renderGates();renderInspector();renderAudit()}
async function refresh(releaseId){
 try{data=await call('/release/api/state'+(releaseId?'?release_id='+encodeURIComponent(releaseId):''));selectedGate=selectedGate&&data.gates.some(g=>g.id===selectedGate)?selectedGate:data.gates[0].id;render()}
 catch(error){toast(error.message)}
}
async function perform(form,action){
 if(busy)return;busy=true;const buttons=[...form.querySelectorAll('button')];buttons.forEach(b=>b.disabled=true);const status=form.querySelector('.form-status');if(status)status.textContent='Validating and saving…';
 try{await action();await refresh();toast('Release evidence workspace updated')}catch(error){if(status)status.textContent=error.message;else toast(error.message)}finally{busy=false;buttons.forEach(b=>b.disabled=false)}
}
function startAttempt(event){event.preventDefault();const f=event.target,values=Object.fromEntries(new FormData(f));perform(f,()=>call('/release/api/attempts',{release_id:data.release.id,gate_id:selectedGate,...values}))}
function submitEvidence(event){event.preventDefault();const f=event.target,values=Object.fromEntries(new FormData(f));let facts;try{facts=JSON.parse(values.facts)}catch{ f.querySelector('.form-status').textContent='Facts must be valid JSON.';return}delete values.facts;const attempt=data.gates.find(g=>g.id===selectedGate).latest_attempt;perform(f,()=>call('/release/api/evidence',{release_id:data.release.id,gate_id:selectedGate,attempt_id:attempt.id,facts,...values}))}
function reviewEvidence(event){event.preventDefault();const f=event.target,values=Object.fromEntries(new FormData(f));perform(f,()=>call('/release/api/review',{evidence_id:data.gates.find(g=>g.id===selectedGate).latest_evidence.id,decision:event.submitter.value,...values}))}
$('releaseSelect').onchange=event=>{selectedGate=null;refresh(event.target.value)};
for(const button of document.querySelectorAll('[data-filter]'))button.onclick=()=>{filter=button.dataset.filter;for(const b of document.querySelectorAll('[data-filter]')){b.classList.toggle('selected',b===button);b.setAttribute('aria-pressed',String(b===button))}renderGates()};
$('gateSearch').oninput=renderGates;
$('newRelease').onclick=()=>$('releaseDialog').showModal();
for(const id of ['closeRelease','cancelRelease'])$(id).onclick=()=>$('releaseDialog').close();
$('releaseForm').onsubmit=event=>{event.preventDefault();const f=event.target,v=Object.fromEntries(new FormData(f));v.synthetic=f.elements.synthetic.checked;perform(f,async()=>{const result=await call('/release/api/releases',v);data=result;selectedGate=data.gates[0].id;$('releaseDialog').close();render();f.reset();f.elements.synthetic.checked=true})};
$('exportRelease').onclick=()=>{const a=document.createElement('a');a.href='/release/api/export?release_id='+encodeURIComponent(data.release.id);a.download=data.release.project+'-release-evidence.json';document.body.append(a);a.click();a.remove()};
window.addEventListener('beforeinstallprompt',event=>{event.preventDefault();installPrompt=event;$('installPwa').hidden=false});
$('installPwa').onclick=async()=>{if(!installPrompt)return;await installPrompt.prompt();installPrompt=null;$('installPwa').hidden=true};
if('serviceWorker' in navigator)window.addEventListener('load',()=>navigator.serviceWorker.register('/release-sw.js').catch(()=>{}));
window.addEventListener('offline',()=>toast('Offline. The application shell is available, but evidence APIs require reconnection.'));
refresh();
