import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import vm from 'node:vm';
import { execFileSync } from 'node:child_process';
import { COMMIT, TREE, FILE_SHA256 } from './readiness_v98_fixture.mjs';

const git = (...args) => execFileSync('git', args, { cwd: new URL('../..', import.meta.url), encoding: null });
const sha = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
assert.equal(git('rev-parse', `${COMMIT}^{tree}`).toString().trim(), TREE);
for (const [path, digest] of Object.entries(FILE_SHA256)) assert.equal(sha(git('show', `${COMMIT}:${path}`)), digest, path);
const app = git('show', `${COMMIT}:app/static/app.js`).toString();
const shared = git('show', `${COMMIT}:app/static/shared-primitives.js`).toString();
const readiness = app.split('// >>> READINESS', 2)[1].split('// <<< READINESS', 1)[0];
const marked = name => {
  const match = `${shared}\n${app}`.match(new RegExp(`// >>> ${name}\\n([\\s\\S]*?)// <<< ${name}`));
  assert.ok(match, `${name} marker`);
  return match[1];
};
class CL { constructor(){this.s=new Set(['hidden']);} add(x){this.s.add(x)} remove(x){this.s.delete(x)} toggle(x,f){f?this.s.add(x):this.s.delete(x)} contains(x){return this.s.has(x)} }
let activeElement = null;
const elements = {};
function el(id){ return { id, value:'', dataset:{}, textContent:'', disabled:false, hidden:false, isConnected:true, classList:new CL(), focus(){activeElement=this}, contains(node){return Object.values(elements).includes(node)}, querySelectorAll(){return focusables} }; }
for (const id of ['#today-readiness','#readiness-summary','#readiness-pain','#readiness-completion','#dismiss-readiness-completion','#day-loop-rail','#readiness-sheet','#readiness-form','#readiness-date','#readiness-sleep-quality','#readiness-energy','#readiness-soreness','#readiness-hunger','#readiness-stress','#readiness-pain-status','#readiness-pain-note','#readiness-pain-note-field','#readiness-available-time','#readiness-intent','#save-readiness','#readiness-message','#open-readiness','#close-readiness','#reload-readiness','#discard-readiness-draft','#retry-readiness']) elements[id]=el(id);
const scaleButtons=[]; for(const field of ['sleep-quality','energy','soreness','hunger','stress']) for(let n=1;n<=5;n++){const b=el(`#${field}-${n}`);b.dataset.readinessScale=field;b.dataset.value=String(n);b.setAttribute=(k,v)=>{b[k]=v};scaleButtons.push(b)}
const focusables=[elements['#close-readiness'],...scaleButtons,elements['#save-readiness']];
const pending=[];
const document={get activeElement(){return activeElement},body:{classList:{contains:()=>false}},querySelectorAll:s=>s==='[data-readiness-scale]'?scaleButtons:[],addEventListener(){}};
const context=vm.createContext({console,Date,Math,crypto,document,requestAnimationFrame:fn=>fn(),logoutPending:false,authViewGeneration:7,readinessRequestId:0,readinessRequestKey:null,readinessExpectedRevisionId:null,readinessSubmitting:false,readinessLoadedDate:null,$:s=>elements[s]||null,localDateYmd:()=> '2060-01-10',escapeHtml:String,setMessage:(s,t,k='ok')=>{elements[s].textContent=t;elements[s].kind=k},api:(path,options)=>new Promise((resolve,reject)=>pending.push({path,options,resolve,reject})),refreshCoachNoteForVisibleToday(){},refreshTodayPlanForVisibleToday(){}});
vm.runInContext(readiness, context);
const server = {readiness:{revision_id:12,date:'2060-01-10',sleep_quality:null,energy:2,soreness:null,hunger:null,stress:null,pain_status:null,pain_note:'',available_time_minutes:null,intent:null},known:['energy'],unknown:[],freshness:{status:'current'},provenance:{revision_id:12}};
let load=context.loadReadiness(7); pending.shift().resolve(server); await load;
await context.openReadinessSheet(elements['#open-readiness']);
elements['#readiness-energy'].value='0'; elements['#readiness-sleep-quality'].value=''; elements['#readiness-pain-status'].value='present'; elements['#readiness-pain-note'].value='left knee at depth'; elements['#readiness-available-time'].value='0'; context.readinessDirty=true;
const dirtyKey=context.readinessFormRequestKey, dirtyRevision=context.readinessFormRevisionId;
context.closeReadinessSheet(); await context.openReadinessSheet(elements['#open-readiness']);
assert.equal(elements['#readiness-energy'].value,'2', 'v98 close/reopen replaces the dirty answer');
assert.equal(elements['#readiness-pain-note'].value,'', 'v98 close/reopen loses the pain note');
assert.equal(context.readinessFormRequestKey, dirtyKey, 'same-head reopen happens to retain identity in v98');

// Escape follows the same close path, then reopen reloads persisted values.
elements['#readiness-energy'].value='4'; elements['#readiness-pain-note'].value='escape draft'; context.readinessDirty=true;
context.handleReadinessDialogKeydown({key:'Escape',preventDefault(){}}); await context.openReadinessSheet(elements['#open-readiness']);
assert.equal(elements['#readiness-energy'].value,'2'); assert.equal(elements['#readiness-pain-note'].value,'');
assert.equal(context.readinessFormRevisionId, dirtyRevision);

// A same-day remote head advance changes both the hidden draft and its operation identity.
elements['#readiness-energy'].value='5'; elements['#readiness-pain-note'].value='remote-head draft'; context.readinessDirty=true;
const headKey=context.readinessFormRequestKey;
load=context.loadReadiness(7); const headRequest=pending.shift(); headRequest.resolve({...server,readiness:{...server.readiness,revision_id:13,energy:3},provenance:{revision_id:13}}); await load;
context.closeReadinessSheet(); await context.openReadinessSheet(elements['#open-readiness']);
assert.equal(elements['#readiness-energy'].value,'3'); assert.equal(elements['#readiness-pain-note'].value,'');
assert.notEqual(context.readinessFormRequestKey,headKey,'v98 remote-head reopen replaces operation identity');

// The shipped v98 update UI accepts Update now even with readinessDirty=true.
const reloads=[];
Object.assign(context, {
  window:{location:{reload:()=>reloads.push('reload')}}, navigator:{}, workoutActive:false,
  readinessDirty:true, coachingProfileDirty:false, bodyMetricOperation:null, savedMealOperation:null,
  recipeLogOperation:null, currentWorkoutDraftIsResumable:()=>false,
  localLabelMedia:{state:{phase:'idle'}}, localMealPhoto:{state:{phase:'idle'}}, visionReviewSession:{phase:'idle'},
  clearVisionSession(){},clearLocalLabelMedia(){},clearLocalMealPhoto(){},
});
for (const id of ['#food-finder-modal','#food-review-modal','#exercise-picker-modal','#repeat-review-modal','#update-ready','#update-ready-detail','#update-ready-apply','#update-ready-later']) if(!elements[id]) elements[id]=el(id);
vm.runInContext(marked('PWA_UPDATE'),context); vm.runInContext(marked('UPDATE_DIRTY_FORMS'),context);
vm.runInContext('const dirtyForms=new DirtyFormTracker(); const pwaUpdate=new PwaUpdateState({hadControllerAtLoad:true}); this.pwaUpdate=pwaUpdate; this.dirtyForms=dirtyForms;',context);
vm.runInContext(marked('PWA_UPDATE_BLOCKERS'),context); vm.runInContext(marked('PWA_UPDATE_UI'),context);
assert.equal(context.handleServiceWorkerUpdate(),'defer');
context.applyPendingUpdate();
assert.deepEqual(reloads,['reload'],'v98 Update now discards the dirty in-memory draft');
console.log('exact v98 RED evidence: close/reopen loss, Escape/reopen loss, request replacement, and dirty Update now discard reproduced');
