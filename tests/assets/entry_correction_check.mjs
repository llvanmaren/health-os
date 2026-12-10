import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import {test} from 'node:test';
const src=fs.readFileSync('app/static/app.js','utf8');
function setup(){
 const block=src.match(/\/\/ >>> ENTRY_CORRECTION\n([\s\S]*?)\/\/ <<< ENTRY_CORRECTION/);
 assert.ok(block,'distinct shipped logged-entry correction flow');
 const els=new Map(); let focus=null;
 const $=s=>{if(!els.has(s)){const classes=new Set(['hidden']);els.set(s,{value:'',textContent:'',innerHTML:'',disabled:false,
 classList:{add:x=>classes.add(x),remove:x=>classes.delete(x),contains:x=>classes.has(x),toggle:(x,b)=>b?classes.add(x):classes.delete(x)},
 querySelectorAll:()=>[],setAttribute(){},removeAttribute(){},focus(){focus=s}})}return els.get(s)};
 const calls=[],pending=[];let rendered=null;
 const c={$,console,JSON,Number,Object,Array,Set,authViewGeneration:1,logoutPending:false,nutritionDiaryRequestId:0,
 navigator:{onLine:true},document:{querySelectorAll:()=>[],contains:()=>true,activeElement:$('#origin')},appCard:{children:[]},
 newIdempotencyKey:()=>`edit-key-${calls.length}`,escapeHtml:String,mealDraftNutrients:v=>JSON.stringify(v),
 setMessage:(s,m)=>$(s).textContent=m,clearTabState(){},
 renderNutritionDiary:d=>{rendered=d},loadPreviousMealActions(){},renderNutritionDashboard(){},localDateYmd:()=> '2026-09-09',
 loadStatus:async()=>{},
 api:(path,options={})=>{calls.push({path,body:options.body && JSON.parse(options.body)});return new Promise((resolve,reject)=>pending.push({resolve,reject}))}};
 vm.createContext(c);vm.runInContext(src.match(/\/\/ >>> NUTRIENT_KNOWLEDGE_UI\n([\s\S]*?)\/\/ <<< NUTRIENT_KNOWLEDGE_UI/)[1],c);vm.runInContext(src.match(/\/\/ >>> TODAY_DATE_HELPERS\n([\s\S]*?)\/\/ <<< TODAY_DATE_HELPERS/)[1],c);vm.runInContext(block[1]+';this.editor=()=>entryCorrection;',c);
 $('#nutrition-date').value='2026-09-08';
 return {c,$,calls,pending,focus:()=>focus,rendered:()=>rendered};
}
const entry={id:1,revision:0,date:'2026-09-08',meal:'Lunch',notes:'private note',food_name:'Synthetic oats',serving:'old portion',source:'user',amount:{multiplier:1},portion:null};
async function opened(x,action='edit'){const p=x.c.openEntryCorrection(1,action,x.$('#origin'));x.pending.at(-1).resolve(entry);await p;}
async function reviewed(x){await opened(x);const p=x.c.reviewEntryCorrection();x.pending.at(-1).resolve({after:entry,review_fingerprint:'a'.repeat(64)});await p;}
test('opening only reads and describes stored legacy multiplier',async()=>{const x=setup();await opened(x);assert.equal(x.calls.length,1);assert.equal(x.c.editor().entry.notes,'private note');assert.match(x.$('#entry-portion-help').textContent,/1 = the original portion, 0.5 = half\. Original: old portion\./);});
test('offline never sends and reconnect never auto-sends',async()=>{const x=setup();await reviewed(x);x.c.navigator.onLine=false;await x.c.submitEntryCorrection();assert.equal(x.calls.length,2);x.c.navigator.onLine=true;assert.equal(x.calls.length,2)});
test('ambiguous retry retains identical body and suppresses double submit',async()=>{const x=setup();await reviewed(x);const p=x.c.submitEntryCorrection();await x.c.submitEntryCorrection();assert.equal(x.calls.length,3);x.pending.at(-1).reject(new Error('lost'));await p;const first=x.calls.at(-1);x.$('#entry-notes').value='tampering';const retry=x.c.submitEntryCorrection();assert.deepEqual(x.calls.at(-1),first);x.pending.at(-1).resolve({contexts:{'2026-09-08':{diary:{date:'2026-09-08',entries:[]},summary:{}}}});await retry;assert.equal(x.c.editor(),null);assert.ok(x.rendered());});
test('expiry clears transient entry and rejects pending read',async()=>{const x=setup();const p=x.c.openEntryCorrection(1,'edit');x.c.clearEntryCorrection();x.c.authViewGeneration++;x.pending.at(-1).resolve(entry);await p;assert.equal(x.c.editor(),null);assert.equal(x.$('#entry-notes').value,'');assert.equal(x.$('#entry-correction-preview').innerHTML,'');});
test('cancel restores focus and makes no writes',async()=>{const x=setup();await opened(x);x.c.closeEntryCorrection();assert.equal(x.focus(),'#origin');assert.equal(x.calls.length,1);});
test('stale write releases retry body and requires fresh review',async()=>{const x=setup();await reviewed(x);const p=x.c.submitEntryCorrection();x.pending.at(-1).reject(Object.assign(new Error('changed'),{status:409}));await p;assert.equal(x.c.editor().submitted,null);assert.equal(x.c.editor().review,null);assert.match(x.$('#entry-correction-message').textContent,/changed/);});
test('authoritative duplicate destination updates both dated headings',()=>{const x=setup();x.$('#nutrition-selected-heading').textContent='Nutrition · old';x.$('#nutrition-diary-heading').textContent='Food diary · old';x.c.renderCorrectionContexts({contexts:{'2026-09-08':{diary:{date:'2026-09-08'},summary:{}}}});assert.equal(x.$('#nutrition-selected-heading').textContent,'Nutrition · 2026-09-08');assert.equal(x.$('#nutrition-diary-heading').textContent,'Food diary · 2026-09-08');});
