import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const html = fs.readFileSync(new URL('../../app/static/index.html', import.meta.url), 'utf8') + '\n' + fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const block = html.split('// >>> READINESS', 2)[1].split('// <<< READINESS', 1)[0];
class CL { constructor(){this.s=new Set(['hidden']);} add(x){this.s.add(x)} remove(x){this.s.delete(x)} toggle(x,f){f?this.s.add(x):this.s.delete(x)} contains(x){return this.s.has(x)} }
let activeElement=null;
function el(id){ return {id,value:'',dataset:{},textContent:'',disabled:false,hidden:false,open:false,classList:new CL(),focus(){activeElement=this},contains(node){return Object.values(els).includes(node)},querySelectorAll(){return focusables}}; }
const ids = ['#today-readiness','#readiness-summary','#readiness-pain','#readiness-completion','#dismiss-readiness-completion','#day-loop-rail','#readiness-sheet','#readiness-form','#readiness-date','#readiness-sleep-quality','#readiness-energy','#readiness-soreness','#readiness-hunger','#readiness-stress','#readiness-pain-status','#readiness-pain-note','#readiness-pain-note-field','#readiness-available-time','#readiness-intent','#save-readiness','#readiness-message','#open-readiness','#close-readiness','#reload-readiness','#discard-readiness-draft','#retry-readiness'];
const els={}; for(const id of ids) els[id]=el(id);
const scaleButtons=[]; for(const field of ['sleep-quality','energy','soreness','hunger','stress']) for(let n=1;n<=5;n++){const b=el(`#${field}-${n}`);b.dataset.readinessScale=field;b.dataset.value=String(n);b.setAttribute=(k,v)=>{b[k]=v};scaleButtons.push(b)}
const focusables=[els['#close-readiness'],...scaleButtons,els['#save-readiness']];
const pending=[];
const document={get activeElement(){return activeElement},querySelectorAll:s=>s==='[data-readiness-scale]'?scaleButtons:[],addEventListener(){}};
let logicalDate='2060-01-10';
const context={console,Date,Math,JSON,crypto,document,requestAnimationFrame:fn=>fn(),logoutPending:false,authViewGeneration:0,readinessRequestId:0,readinessLifecycleEpoch:0,readinessRequestKey:null,readinessExpectedRevisionId:null,readinessSubmitting:false,readinessLoadedDate:null,readinessDraft:null,$:s=>els[s]||null,localDateYmd:()=>logicalDate,escapeHtml:String,setMessage:(s,t,k='ok')=>{els[s].textContent=t;els[s].kind=k},api:(path,options)=>new Promise((resolve,reject)=>pending.push({path,options,resolve,reject})),refreshCoachNoteForVisibleToday:()=>{context.coach=(context.coach||0)+1},refreshTodayPlanForVisibleToday:()=>{context.plan=(context.plan||0)+1}};
vm.createContext(context);
vm.runInContext(html.slice(html.indexOf('    function localNoonFromYmd('), html.indexOf('    function updatePageHeader(')), context);
vm.runInContext(html.slice(html.indexOf('    function updateTodayStatusSentence('), html.indexOf('    function renderTodayStatus(')), context); vm.runInContext(block,context);
context.logoutPending=true; await context.loadReadiness(); assert.equal(pending.length,0); context.logoutPending=false;
let load=context.loadReadiness(); let req=pending.shift(); assert(req.path.includes('date=2060-01-10')); req.resolve({readiness:{revision_id:2,date:'2060-01-10',sleep_quality:4,energy:null,soreness:2,hunger:null,stress:3,pain_status:'present',pain_note:'private',available_time_minutes:0,intent:'unsure'},known:['sleep_quality'],unknown:['energy'],freshness:{status:'current'},provenance:{revision_id:2}}); await load;
assert(els['#readiness-summary'].textContent.includes('Sleep 4/5')); assert(!els['#readiness-summary'].textContent.includes('private'));
// available_time_minutes is 0 in this payload: the falsy value the plan's
// zero-minute conflict is built on must still render on the card.
assert(els['#readiness-summary'].textContent.includes('0 min available'));
// A reported pain answer is named on the card; the private note never is.
assert.equal(els['#readiness-pain'].textContent,'Pain reported'); assert.equal(els['#readiness-pain'].dataset.pain,'present'); assert(!els['#readiness-pain'].classList.contains('hidden')); assert(!els['#readiness-pain'].textContent.includes('private'));
els['#open-readiness'].focus(); await context.openReadinessSheet(els['#open-readiness']); assert.equal(els['#readiness-sleep-quality'].value,'4'); assert.equal(els['#readiness-energy'].value,''); assert.equal(els['#readiness-available-time'].value,0); assert.equal(els['#readiness-pain-note'].value,'private'); assert.equal(activeElement,els['#close-readiness']);
context.setReadinessScale('energy',3); assert.equal(els['#readiness-energy'].value,'3');
els['#readiness-sleep-quality'].value=''; els['#readiness-available-time'].value='0'; els['#readiness-pain-status'].value='present'; els['#readiness-pain-note'].value='left knee at depth'; context.noteReadinessDraftInput();
const originalKey=context.readinessFormRequestKey, originalRevision=context.readinessFormRevisionId;
const writesBeforeClose=pending.filter(item=>item.options?.method).length;
context.closeReadinessSheet(); assert.equal(pending.filter(item=>item.options?.method).length,writesBeforeClose);
await context.openReadinessSheet(els['#open-readiness']);
assert.equal(pending.filter(item=>item.options?.method).length,writesBeforeClose);
assert.equal(els['#readiness-energy'].value,'3'); assert.equal(els['#readiness-sleep-quality'].value,''); assert.equal(els['#readiness-available-time'].value,'0'); assert.equal(els['#readiness-pain-note'].value,'left knee at depth'); assert.equal(context.readinessFormRequestKey,originalKey); assert.equal(context.readinessFormRevisionId,originalRevision); assert(els['#readiness-message'].textContent.includes('Unsaved')); assert(els['#readiness-message'].textContent.includes('app remains open'));
let background=context.loadReadiness(); req=pending.shift();
// Even a same-date refresh must conceal the prior pain answer while pending.
assert.equal(els['#readiness-pain'].textContent,''); assert(els['#readiness-pain'].classList.contains('hidden'));
req.resolve({readiness:{revision_id:8,date:'2060-01-10',sleep_quality:5,energy:5},known:[],unknown:[],freshness:{status:'current'},provenance:{revision_id:8}}); await background;
assert.equal(context.readinessFormRequestKey,originalKey); assert.equal(context.readinessFormRevisionId,originalRevision); assert.equal(els['#readiness-energy'].value,'3'); assert(!els['#reload-readiness'].classList.contains('hidden'));
// A check-in that omits the pain answer reads as unanswered, never as no pain.
assert.equal(els['#readiness-pain'].textContent,'Pain not answered'); assert.equal(els['#readiness-pain'].dataset.pain,'unanswered');
context.reloadReadinessForm(); assert.equal(context.readinessFormRevisionId,8); assert.equal(els['#readiness-energy'].value,'5');
activeElement=focusables.at(-1); let prevented=false; context.handleReadinessDialogKeydown({key:'Tab',shiftKey:false,preventDefault(){prevented=true}}); assert(prevented); assert.equal(activeElement,focusables[0]);
context.handleReadinessDialogKeydown({key:'Escape',preventDefault(){}}); assert(els['#readiness-sheet'].classList.contains('hidden')); assert.equal(activeElement,els['#open-readiness']);
context.clearReadiness(); assert.equal(context.readinessDraft,null); assert.equal(els['#readiness-pain-note'].value,''); assert.equal(els['#readiness-summary'].textContent,'');
context.readinessFormRequestKey='readiness-lock-0001'; context.readinessFormRevisionId=null; els['#readiness-date'].value='2060-01-10'; els['#readiness-energy'].value='3'; els['#readiness-available-time'].value='0'; els['#readiness-pain-status'].value='present'; els['#readiness-pain-note'].value='exact private note';
let save=context.submitReadiness(); assert.equal(els['#save-readiness'].disabled,true); req=pending.shift(); assert.equal(req.options.method,'PUT'); let sent=JSON.parse(req.options.body); assert.equal(sent.energy,3); assert.equal(sent.sleep_quality,null); assert.equal(sent.available_time_minutes,0); assert.equal(sent.pain_status,'present'); assert.equal(sent.pain_note,'exact private note'); req.resolve({readiness:{revision_id:3,date:'2060-01-10',sleep_quality:null,energy:3,soreness:null,hunger:null,stress:null,pain_status:'present',pain_note:'exact private note',available_time_minutes:0,intent:null},known:['energy'],unknown:[],freshness:{status:'current'},provenance:{revision_id:3},revision_id:3}); await save; assert.equal(context.coach,1); assert.equal(context.plan,1); assert.equal(context.readinessDraft,null); assert.equal(els['#save-readiness'].disabled,false); assert(!els['#readiness-completion'].classList.contains('hidden')); assert.equal(els['#readiness-completion'].hidden,false);
els['#dismiss-readiness-completion'].focus(); context.hideReadinessCompletion(true); assert(els['#readiness-completion'].classList.contains('hidden')); assert.equal(els['#readiness-completion'].hidden,true); assert.equal(activeElement,els['#day-loop-rail']);
// A failed save attempt clears the prior acknowledgment and never shows a new one.
els['#readiness-date'].value='2060-01-10'; context.readinessFormRequestKey='readiness-failed-0001'; context.readinessFormRevisionId=3;
els['#readiness-energy'].value='0'; els['#readiness-sleep-quality'].value=''; els['#readiness-pain-status'].value='present'; els['#readiness-pain-note'].value='retry me'; context.noteReadinessDraftInput();
let failedSave=context.submitReadiness(); req=pending.shift(); const failedBody=req.options.body; req.reject(new Error('offline')); await failedSave; assert(els['#readiness-completion'].classList.contains('hidden')); assert.equal(context.readinessDraft.body.request_id,'readiness-failed-0001');
context.closeReadinessSheet(); await context.openReadinessSheet(els['#open-readiness']); assert.equal(els['#readiness-energy'].value,'0'); assert.equal(els['#readiness-sleep-quality'].value,''); assert.equal(els['#readiness-pain-note'].value,'retry me');
let retrySave=context.submitReadiness(); req=pending.shift(); assert.equal(req.options.body,failedBody,'uncertain retry body and request identity must remain byte-for-byte stable'); req.reject(new Error('still offline')); await retrySave;
let old=context.loadReadiness(0); req=pending.shift(); context.authViewGeneration=1; req.resolve({readiness:{revision_id:99,date:'2060-01-10',energy:5},known:['energy'],unknown:[],freshness:{status:'current'},provenance:{revision_id:99}}); await old; assert(!els['#readiness-summary'].textContent.includes('5/5'));
context.authViewGeneration=1; let failed=context.loadReadiness(1); req=pending.shift(); req.reject(new Error('offline')); await failed; assert.equal(els['#readiness-summary'].textContent,'Readiness unavailable.'); assert(!els['#retry-readiness'].classList.contains('hidden'));
// An explicit "none" must read as no pain, a date with no check-in must show no
// pain answer at all, and a failed refresh must not leave a stale answer behind.
context.renderReadiness({readiness:{revision_id:20,date:'2060-01-10',energy:3,pain_status:'none',pain_note:''},known:['energy'],unknown:[],freshness:{status:'current'},provenance:{revision_id:20}},'2060-01-10');
assert.equal(els['#readiness-pain'].textContent,'No pain reported'); assert.equal(els['#readiness-pain'].dataset.pain,'none'); assert(!els['#readiness-pain'].classList.contains('hidden'));
context.renderReadiness({readiness:null,known:[],unknown:[],freshness:{status:'unknown'},provenance:{revision_id:null}},'2060-01-10');
assert.equal(els['#readiness-pain'].textContent,''); assert(els['#readiness-pain'].classList.contains('hidden'));
context.renderReadiness({readiness:{revision_id:21,date:'2060-01-10',pain_status:'present',pain_note:'left knee'},known:[],unknown:[],freshness:{status:'current'},provenance:{revision_id:21}},'2060-01-10');
assert.equal(els['#readiness-pain'].textContent,'Pain reported'); assert(!els['#readiness-summary'].textContent.includes('knee'));
context.authViewGeneration=2; let painFailed=context.loadReadiness(2); req=pending.shift(); req.reject(new Error('offline')); await painFailed;
assert.equal(els['#readiness-pain'].textContent,''); assert(els['#readiness-pain'].classList.contains('hidden'));
// A form opened before midnight must never PUT the prior date. Load today's exact
// record, discard the prior-day fields, reopen, and require an explicit review.
context.renderReadiness({readiness:{revision_id:10,date:'2060-01-10',energy:2},known:['energy'],unknown:[],freshness:{status:'current'},provenance:{revision_id:10}},'2060-01-10');
context.reloadReadinessForm(); els['#readiness-sheet'].classList.remove('hidden');
els['#readiness-energy'].value='4'; els['#readiness-pain-note'].value='yesterday only';
const priorDayKey=context.readinessFormRequestKey; logicalDate='2060-01-11';
let midnightSubmit=context.submitReadiness(); req=pending.shift();
assert.equal(req.options,undefined); assert(req.path.includes('date=2060-01-11')); assert(!pending.some(p=>p.options?.method==='PUT'));
req.resolve({readiness:{revision_id:11,date:'2060-01-11',energy:1,pain_note:''},known:['energy'],unknown:[],freshness:{status:'current'},provenance:{revision_id:11}}); await midnightSubmit;
assert(!els['#readiness-sheet'].classList.contains('hidden')); assert.equal(els['#readiness-date'].value,'2060-01-11'); assert.equal(els['#readiness-energy'].value,'1'); assert.equal(els['#readiness-pain-note'].value,''); assert.notEqual(context.readinessFormRequestKey,priorDayKey); assert(els['#readiness-message'].textContent.includes('Review'));
// A direct 409 (without a prior background GET) refreshes the exact-date head but
// preserves every visible edit and the idempotency key until Reload is chosen.
els['#readiness-energy'].value='4'; els['#readiness-pain-note'].value='unsaved'; context.readinessDirty=true;
const conflictKey=context.readinessFormRequestKey, conflictRevision=context.readinessFormRevisionId;
let conflictSubmit=context.submitReadiness(); req=pending.shift(); assert.equal(req.options.method,'PUT'); const conflictError=new Error('Readiness changed'); conflictError.status=409; req.reject(conflictError);
await new Promise(resolve=>setImmediate(resolve)); req=pending.shift(); assert(req.path.includes('date=2060-01-11')); req.resolve({readiness:{revision_id:12,date:'2060-01-11',energy:5,pain_note:'server'},known:['energy'],unknown:[],freshness:{status:'current'},provenance:{revision_id:12}}); await conflictSubmit;
assert.equal(els['#readiness-energy'].value,'4'); assert.equal(els['#readiness-pain-note'].value,'unsaved'); assert.equal(context.readinessFormRequestKey,conflictKey); assert.equal(context.readinessFormRevisionId,conflictRevision); assert(!els['#reload-readiness'].classList.contains('hidden')); assert(els['#readiness-message'].textContent.includes('Reload'));
// Midnight: never open from the prior date or carry its revision anchor into the new date.
context.closeReadinessSheet(); logicalDate='2060-01-12'; let midnightOpen=context.openReadinessSheet(els['#open-readiness']); assert(els['#readiness-sheet'].classList.contains('hidden')); req=pending.shift(); assert(req.path.includes('date=2060-01-12')); assert.equal(els['#readiness-sleep-quality'].value,''); req.resolve({readiness:null,known:[],unknown:[],freshness:{status:'unknown'},provenance:{revision_id:null}}); await midnightOpen; assert(!els['#readiness-sheet'].classList.contains('hidden')); assert.equal(els['#readiness-date'].value,'2060-01-12'); assert.equal(context.readinessFormRevisionId,null); assert.equal(els['#readiness-sleep-quality'].value,'');
context.closeReadinessSheet(); logicalDate='2060-01-13'; let unavailableOpen=context.openReadinessSheet(els['#open-readiness']); req=pending.shift(); req.reject(new Error('offline')); await unavailableOpen; assert(els['#readiness-sheet'].classList.contains('hidden')); assert.equal(els['#readiness-summary'].textContent,'Readiness unavailable.');
// Even when the new-date refresh fails, the ownership transition synchronously
// erases yesterday's private DOM values, dirty flag, and operation anchors.
logicalDate='2060-01-14'; context.readinessLoadedDate='2060-01-14'; context.readinessFormRequestKey='readiness-yesterday-0001'; context.readinessFormRevisionId=12; els['#readiness-date'].value='2060-01-13'; els['#readiness-pain-status'].value='present'; els['#readiness-pain-note'].value='must erase'; els['#readiness-energy'].value='4'; context.noteReadinessDraftInput();
const staleOwnershipKey=context.readinessFormRequestKey;
const writesBeforeOwnershipChange=pending.filter(item=>item.options?.method).length;
await context.openReadinessSheet(els['#open-readiness']); assert.equal(context.readinessDraft,null); assert.equal(context.readinessDirty,false); assert.notEqual(context.readinessFormRequestKey,staleOwnershipKey); assert.equal(context.readinessFormRevisionId,null); assert.equal(els['#readiness-pain-note'].value,''); assert.equal(els['#readiness-energy'].value,''); assert.equal(pending.filter(item=>item.options?.method).length,writesBeforeOwnershipChange);
// A PUT settling after page teardown must not repopulate private state, reveal a
// completion, refresh dependent cards, or leave the restored BFCache form disabled.
context.readinessLoadedDate=logicalDate; context.readinessFormRequestKey='readiness-late-0001'; context.readinessFormRevisionId=null; els['#readiness-date'].value=logicalDate; els['#readiness-energy'].value='2'; els['#readiness-pain-status'].value='present'; els['#readiness-pain-note'].value='late teardown secret'; context.noteReadinessDraftInput();
const coachBeforeLate=context.coach||0, planBeforeLate=context.plan||0; let lateSave=context.submitReadiness(); req=pending.shift(); assert.equal(req.options.method,'PUT'); assert.equal(els['#save-readiness'].disabled,true); context.clearReadiness(); assert.equal(els['#save-readiness'].disabled,false); req.resolve({readiness:{revision_id:13,date:logicalDate,energy:2,pain_status:'present',pain_note:'late teardown secret'},known:['energy'],unknown:[],freshness:{status:'current'},provenance:{revision_id:13}}); await lateSave;
assert.equal(els['#readiness-summary'].textContent,''); assert.equal(els['#readiness-pain-note'].value,''); assert(els['#readiness-sheet'].classList.contains('hidden')); assert(els['#readiness-completion'].classList.contains('hidden')); assert.equal(context.coach||0,coachBeforeLate); assert.equal(context.plan||0,planBeforeLate);
context.clearReadiness(); assert.equal(els['#readiness-message'].textContent,''); assert(els['#readiness-pain-note-field'].classList.contains('hidden'));
assert.equal(els['#readiness-pain'].textContent,''); assert(els['#readiness-pain'].classList.contains('hidden'));
console.log('readiness DOM anchor/modal/scale/pain/error/privacy/race/lock/unknown/refresh checks passed');
