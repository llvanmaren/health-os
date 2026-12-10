import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import {test} from 'node:test';
const src=fs.readFileSync('app/static/app.js','utf8');
function setup(){
 const block=src.slice(src.indexOf('    let copyPreviewPlan = null;'),src.indexOf('    let activeMealTemplateId'));
 const els=new Map();const $=s=>{if(!els.has(s))els.set(s,{value:'',disabled:false,innerHTML:'',textContent:'',classList:{add(){},remove(){},toggle(){}}});return els.get(s)};
 const calls=[],pending=[];
 const c={$,JSON,console,logoutPending:false,authViewGeneration:1,navigator:{onLine:true},document:{querySelectorAll:()=>[]},
 newIdempotencyKey:()=> 'copy-synthetic-key',escapeHtml:String,macroLine:()=>'',nutrientSummaryText:()=>'',setMessage:(s,m)=>$(s).textContent=m,
 renderCorrectionContexts(){},loadStatus:async()=>{},api:(path,options)=>{calls.push({path,body:JSON.parse(options.body)});return new Promise((resolve,reject)=>pending.push({resolve,reject}))}};
 vm.createContext(c);vm.runInContext(block+';this.plan=()=>copyPreviewPlan;this.submitted=()=>copySubmitted;',c);
 $('#copy-mode').value='day';$('#copy-source-date').value='2026-09-08';$('#copy-target-date').value='2026-09-09';
 return {c,$,calls,pending};
}
const review={source:{date:'2026-09-08'},target:{date:'2026-09-09'},entries:[],totals:{},entry_count:1,review_fingerprint:'a'.repeat(64)};
async function reviewed(x){const p=x.c.previewCopy();x.pending.at(-1).resolve(review);await p;}
test('changed source fields reject delayed preview',async()=>{const x=setup();const p=x.c.previewCopy();x.$('#copy-source-date').value='2026-09-07';x.c.resetCopyPreview();x.pending.at(-1).resolve(review);await p;assert.equal(x.c.plan(),null)});
test('ambiguous copy retries exact body and does not auto-send on reconnect',async()=>{const x=setup();await reviewed(x);const p=x.c.confirmCopy();await x.c.confirmCopy();assert.equal(x.calls.length,2);x.pending.at(-1).reject(new Error('lost'));await p;const first=x.calls.at(-1);x.c.navigator.onLine=false;await x.c.confirmCopy();assert.equal(x.calls.length,2);x.c.navigator.onLine=true;assert.equal(x.calls.length,2);const retry=x.c.confirmCopy();assert.deepEqual(x.calls.at(-1),first);x.pending.at(-1).resolve({copied:1,target:review.target});await retry;assert.equal(x.c.plan(),null)});
test('definitive 400 releases copy controls for new review',async()=>{const x=setup();await reviewed(x);const p=x.c.confirmCopy();x.pending.at(-1).reject(Object.assign(new Error('invalid source'),{status:400}));await p;assert.equal(x.c.submitted(),false);assert.equal(x.$('#copy-source-date').disabled,false);assert.equal(x.c.plan(),null)});
