import {createHash} from 'node:crypto';
const fingerprint=v=>createHash('sha256').update(JSON.stringify(v, function(k,v){return v&&typeof v==='object'&&!Array.isArray(v)?Object.fromEntries(Object.keys(v).sort().map(k=>[k,v[k]])):v;})).digest('hex');
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import {test} from 'node:test';
const src=fs.readFileSync('app/static/app.js','utf8');
function setup(){
 const block=src.match(/\/\/ >>> PERSONAL_FOOD_EDITOR\n([\s\S]*?)\/\/ <<< PERSONAL_FOOD_EDITOR/);assert.ok(block,'shipped reusable USDA editor exists');
 const els=new Map();const $=s=>{if(!els.has(s)){const cls=new Set();els.set(s,{value:'',textContent:'',innerHTML:'',disabled:false,classList:{add:x=>cls.add(x),remove:x=>cls.delete(x),contains:x=>cls.has(x),toggle:(x,b)=>b?cls.add(x):cls.delete(x)},querySelectorAll:()=>[],focus(){}})}return els.get(s)};
 const calls=[],pending=[];const c={$,JSON,Number,console,setTimeout,clearTimeout,authViewGeneration:1,logoutPending:false,reviewEditing:false,reviewCustom:false,reviewFood:{source:'usda',source_id:'123'},catalogAdd:null,crypto:{randomUUID:()=> 'synthetic-unique-key'},escapeHtml:s=>String(s).replaceAll('<','&lt;'),setValue:(s,v)=>$(s).value=v,setMessage:(s,v)=>$(s).textContent=v,clearCatalogAdd(){},openReview(f,o){c.reviewFood=f;c.opened=o},REVIEW_CUSTOM_MAP:[['#review-cal-input','calories_kcal'],['#review-protein-input','protein_g'],['#review-sugar-input','sugar_g'],['#review-servingg-input','serving_quantity_g']],api:(url,o)=>{calls.push({url,...o});return new Promise((resolve,reject)=>pending.push({resolve,reject}))}};
 vm.createContext(c);
 // Load shipped catalog-edit ownership helpers, as in the HTTP protocol harness.
 // Modal rendering/openReview remain isolated seams; lifecycle helpers are real.
 const editLifecycleStart=src.indexOf('    let catalogEditDraft = null;');
 const editLifecycleEnd=src.indexOf('    function clearCatalogAdd(',editLifecycleStart);
 assert.ok(editLifecycleStart>=0 && editLifecycleEnd>editLifecycleStart);
 vm.runInContext(src.slice(editLifecycleStart,editLifecycleEnd),c);
 vm.runInContext(block[1]+';this.state=()=>personalFoodEditor;',c);return {c,$,calls,pending};
}
const prepared={fdc_id:123,source_snapshot_id:1,source_fingerprint:'a'.repeat(64),expected_revision:0,expected_version_fingerprint:'b'.repeat(64),baseline:{name:'Potatoes',brand:'',calories_kcal:null,protein_g:1.2,sugar_g:0,serving_quantity_g:null,serving_label:''},original:{schema_version:1,normalization_version:'usda-v2',source:{attribution:'USDA',url:'https://fdc.nal.usda.gov/food-details/123/nutrients',fdc_id:123,fetched_at:'synthetic'},normalized:{name:'Potatoes',brand:'',calories_kcal:null,protein_g:1.2,sugar_g:0,serving_quantity_g:null,serving_label:''}}};
async function edit(x){const p=x.c.startPersonalFoodEdit();x.pending.at(-1).resolve(prepared);await p;}
async function review(x){const p=x.c.savePersonalFoodEdit();const payload=JSON.parse(x.calls.at(-1).body);x.pending.at(-1).resolve({food:JSON.parse(x.calls.at(-1).body).food,changes:JSON.parse(x.calls.at(-1).body).food.name === 'Potatoes' ? {} : {name:{before:'Potatoes',after:JSON.parse(x.calls.at(-1).body).food.name}},add_requires_independent_review:true,review_fingerprint:'c'.repeat(64),food_fingerprint:fingerprint(JSON.parse(x.calls.at(-1).body).food),save_request_fingerprint:fingerprint({protocol:'personal-usda-v1',owner:'owner',fdc_id:123,request:{...JSON.parse(x.calls.at(-1).body),review_fingerprint:'c'.repeat(64)}})});await p;}
function savedResult(x){const b=JSON.parse(x.calls.at(-1).body);const food={...b.food,name:'Current',id:9,source:'user',source_id:'123',barcode:'',verified:true,review_fingerprint:'d'.repeat(64),personal_version:{provider:'usda',fdc_id:123,food_id:9,version_id:1,revision:2,source_snapshot_id:1,source_fingerprint:prepared.source_fingerprint,version_fingerprint:'e'.repeat(64)}};return {accepted:{food_id:9,version_id:1,revision:1,source_snapshot_id:1,fingerprint:fingerprint(b.food),request_fingerprint:fingerprint({protocol:'personal-usda-v1',owner:'owner',fdc_id:123,request:Object.fromEntries(Object.entries(b).filter(([k])=>k!=='idempotency_key'))}),idempotency_key:b.idempotency_key},current:{...prepared,baseline:{...b.food,name:'Current'},expected_revision:2,expected_version_fingerprint:'e'.repeat(64),version_id:1,food}};}
test('uncached USDA can edit; review is separate from Save; null and zero survive',async()=>{const x=setup();await edit(x);assert.equal(x.$('#review-cal-input').value,'');assert.equal(x.$('#review-sugar-input').value,0);x.$('#review-name-input').value='Mine';await review(x);assert.equal(x.calls.length,2);const b=JSON.parse(x.calls[1].body);assert.equal(b.food.calories_kcal,null);assert.equal(b.food.sugar_g,0);assert.match(x.$('#personal-food-changes').textContent,/name/);});
test('uncertain Save retries frozen bytes and key; double click cannot submit twice; Save never Adds',async()=>{const x=setup();await edit(x);await review(x);const p=x.c.savePersonalFoodEdit();await x.c.savePersonalFoodEdit();assert.equal(x.calls.length,3);const first=x.calls.at(-1);x.pending.at(-1).reject(new Error('lost'));await p;x.$('#review-name-input').value='tampered';const retry=x.c.savePersonalFoodEdit();assert.deepEqual(x.calls.at(-1),first);x.pending.at(-1).resolve(savedResult(x));await retry;assert.equal(x.c.reviewFood.name,'Current');assert.match(x.$('#personal-food-save-confirmation').textContent,/Saved my version\. Not added/);assert.equal(x.calls.some(v=>v.url.includes('/nutrition/')),false);});
test('held prepare cannot paint or continue after auth generation change',async()=>{const x=setup();const p=x.c.startPersonalFoodEdit();x.c.authViewGeneration++;x.pending.at(-1).resolve(prepared);await p;assert.equal(x.$('#review-name-input').value,'');await x.c.savePersonalFoodEdit();assert.equal(x.calls.length,1);});
test('held Save completion is inert after logout and clears no newer owner',async()=>{const x=setup();await edit(x);await review(x);const p=x.c.savePersonalFoodEdit();x.c.clearPersonalFoodEditor(true);x.c.authViewGeneration++;x.pending.at(-1).resolve({accepted:{food_id:9},current:{fdc_id:123,food:{id:9,name:'private'}}});await p;assert.equal(x.c.opened,undefined);assert.equal(x.$('#review-name-input').value,'');});
test('changed fields invalidate the reviewed request before explicit Save',async()=>{const x=setup();await edit(x);await review(x);x.$('#review-name-input').value='Different';const p=x.c.savePersonalFoodEdit();assert.match(x.calls.at(-1).url,/\/review$/);x.pending.at(-1).resolve({food:{},changes:{},review_fingerprint:'d'.repeat(64)});await p;assert.equal(x.calls.some(v=>v.url.endsWith('/personal-version')),false);});
test('invalid numeric text is rejected rather than changed to unknown',async()=>{const x=setup();await edit(x);x.$('#review-protein-input').value='bad';await x.c.savePersonalFoodEdit();assert.equal(x.calls.length,1);assert.match(x.$('#review-message').textContent,/valid/);});
test('409 releases frozen Save but requires refreshing stale baseline',async()=>{const x=setup();await edit(x);await review(x);const p=x.c.savePersonalFoodEdit();x.pending.at(-1).reject(Object.assign(new Error('stale'),{status:409}));await p;assert.equal(x.c.state().submitted,null);assert.equal(x.c.state().stale,true);await x.c.savePersonalFoodEdit();assert.equal(x.calls.length,3);});

test('INDEPENDENT malformed review must not authorize Save',async()=>{const x=setup();await edit(x);const p=x.c.savePersonalFoodEdit();x.pending.at(-1).resolve({review_fingerprint:'c'.repeat(64),food_fingerprint:fingerprint(JSON.parse(x.calls.at(-1).body).food),save_request_fingerprint:fingerprint({protocol:'personal-usda-v1',owner:'owner',fdc_id:123,request:{...JSON.parse(x.calls.at(-1).body),review_fingerprint:'c'.repeat(64)}})});await p;assert.equal(x.c.state().review,null);});
test('INDEPENDENT malformed successful Save must retain frozen retry',async()=>{const x=setup();await edit(x);await review(x);const p=x.c.savePersonalFoodEdit();x.pending.at(-1).resolve({accepted:{},current:{fdc_id:123,food:{id:999,name:'wrong ordinary food'}}});await p;assert.equal(x.c.opened,undefined);assert.ok(x.c.state().submitted);});
test('INDEPENDENT source barcode must not carry previous selection',async()=>{const x=setup();x.$('#review-barcode-input').value='1234567890123';await edit(x);assert.equal(x.$('#review-barcode-input').value,'');});


for(const field of ['fdc_id','source_snapshot_id','source_fingerprint','expected_revision','expected_version_fingerprint'])test('reject malformed prepare '+field,async()=>{const x=setup();const p=x.c.startPersonalFoodEdit();x.pending.at(-1).resolve({...prepared,[field]:null});await p;assert.equal(x.c.state().prepared,null);});
test('ordinary cached USDA does not request nonexistent personal state',async()=>{const x=setup();vm.runInContext(src.match(/let personalSelectionSequence = 0;[\s\S]*?(?=    function selectCnfFood)/)[0],x.c);const pending=x.c.selectUsdaFood({saved:true,source:'usda',source_id:'123',local_food_id:7});assert.equal(x.calls.at(-1).url,'/api/foods/7');x.pending.at(-1).resolve({food:{id:7,source:'usda',source_id:'123',review_fingerprint:'a'.repeat(64),calories_kcal:88}});await pending;assert.equal(x.c.reviewFood.calories_kcal,88);assert.equal(x.c.reviewFood.review_fingerprint,'a'.repeat(64));});
test('malformed changes are rejected atomically',async()=>{const x=setup();await edit(x);const p=x.c.savePersonalFoodEdit();x.pending.at(-1).resolve({food:JSON.parse(x.calls.at(-1).body).food,changes:{protein_g:{before:1.2,after:999}},review_fingerprint:'c'.repeat(64),food_fingerprint:fingerprint(JSON.parse(x.calls.at(-1).body).food),save_request_fingerprint:fingerprint({protocol:'personal-usda-v1',owner:'owner',fdc_id:123,request:{...JSON.parse(x.calls.at(-1).body),review_fingerprint:'c'.repeat(64)}}),add_requires_independent_review:true});await p;assert.equal(x.c.state().review,null);});

test('held personal read is invalidated by newer selection/close intent',async()=>{const x=setup();vm.runInContext(src.match(/let personalSelectionSequence = 0;[\s\S]*?(?=    function selectCnfFood)/)[0],x.c);const p=x.c.selectUsdaFood({personal_version:{fdc_id:123}});vm.runInContext('++personalSelectionSequence;',x.c);x.c.reviewFood={id:55};x.pending.at(-1).resolve({food:{id:9,personal_version:{fdc_id:123}}});await p;assert.equal(x.c.reviewFood.id,55);for(const name of ['openReview','closeFoodReview','closeFoodFinder','selectCnfFood'])assert.match(src,new RegExp('function '+name+'\\([^\\n]*\\) \\{\\n      \\+\\+personalSelectionSequence;'));});
test('shared submitting reset reapplies editor ownership locks',()=>{assert.match(src,/if \(personalFoodEditor\) syncPersonalEditor\(\);/);});

test('prepare captures bounded candidate query',async()=>{const x=setup();x.c.reviewFood.search_query='potato original';const p=x.c.startPersonalFoodEdit();x.c.reviewFood.search_query='new finder intent';assert.equal(JSON.parse(x.calls[0].body).query,'potato original');x.pending.at(-1).resolve(prepared);await p;});

for(const [field,value] of [['source','off'],['source_id','999'],['barcode','123'],['verified',false]])test('incoherent projection retains exact retry '+field,async()=>{const x=setup();await edit(x);await review(x);const p=x.c.savePersonalFoodEdit();const frozen=x.calls.at(-1);const r=savedResult(x);r.current.food[field]=value;x.pending.at(-1).resolve(r);await p;assert.equal(x.c.state()?.submitted,frozen.body);const retry=x.c.savePersonalFoodEdit();assert.deepEqual(x.calls.at(-1),frozen);x.pending.at(-1).reject(new Error('lost'));await retry;});
for(const field of ['fingerprint','request_fingerprint','revision'])test('receipt binds submission '+field,async()=>{const x=setup();await edit(x);await review(x);const p=x.c.savePersonalFoodEdit();const frozen=x.calls.at(-1);const r=savedResult(x);r.accepted[field]=field==='revision'?2:'f'.repeat(64);x.pending.at(-1).resolve(r);await p;assert.equal(x.c.state()?.submitted,frozen.body);});

function currentState(food,revision=1){const hash=fingerprint(food);return {...prepared,baseline:{...food},expected_revision:revision,expected_version_fingerprint:hash,version_id:1,food:{...food,id:9,source:'user',source_id:'123',barcode:'',verified:true,review_fingerprint:'d'.repeat(64),personal_version:{provider:'usda',fdc_id:123,food_id:9,version_id:1,revision,source_snapshot_id:1,source_fingerprint:prepared.source_fingerprint,version_fingerprint:hash}}};}
for(const newer of [false,true])test('bound no-op receipt accepts '+(newer?'newer current head':'same current head'),async()=>{const x=setup();const initial=currentState(prepared.baseline);const e=x.c.startPersonalFoodEdit();x.pending.at(-1).resolve(initial);await e;await review(x);const p=x.c.savePersonalFoodEdit();const r=savedResult(x);r.accepted.revision=1;r.current=currentState(newer?{...prepared.baseline,name:'Newer'}:prepared.baseline,newer?2:1);x.pending.at(-1).resolve(r);await p;assert.equal(x.c.state(),null);assert.equal(x.c.reviewFood.name,newer?'Newer':'Potatoes');});
test('no-op receipt must not manufacture a new revision',async()=>{const x=setup();const e=x.c.startPersonalFoodEdit();x.pending.at(-1).resolve(currentState(prepared.baseline));await e;await review(x);const p=x.c.savePersonalFoodEdit();const frozen=x.calls.at(-1).body;const r=savedResult(x);r.accepted.revision=2;r.current=currentState(prepared.baseline,2);x.pending.at(-1).resolve(r);await p;assert.equal(x.c.state()?.submitted,frozen);});
test('accepted same-head receipt requires matching current payload',async()=>{const x=setup();await edit(x);await review(x);const p=x.c.savePersonalFoodEdit();const frozen=x.calls.at(-1).body;const r=savedResult(x);r.current=currentState({...prepared.baseline,name:'Unrelated'},1);x.pending.at(-1).resolve(r);await p;assert.equal(x.c.state()?.submitted,frozen);});
for(const action of ['selection','auth'])test('canonical cached GET ignores newer '+action,async()=>{const x=setup();vm.runInContext(src.match(/let personalSelectionSequence = 0;[\s\S]*?(?=    function selectCnfFood)/)[0],x.c);const p=x.c.selectUsdaFood({saved:true,source:'usda',source_id:'123',local_food_id:7});if(action==='auth')x.c.authViewGeneration++;else vm.runInContext('++personalSelectionSequence;',x.c);x.c.reviewFood={id:55};x.pending.at(-1).resolve({food:{id:7,source:'usda',source_id:'123',review_fingerprint:'a'.repeat(64)}});await p;assert.equal(x.c.reviewFood.id,55);});

for (const [label,food,query] of [
 ['Recent catalog name',{id:7,source:'usda',source_id:'123',name:'Synthetic potatoes'},'Synthetic potatoes'],
 ['Recent blank query',{id:7,source:'usda',source_id:'123',name:'  Synthetic potatoes  ',search_query:'   '},'Synthetic potatoes'],
 ['Recent bounded catalog name',{id:7,source:'usda',source_id:'123',name:'x'.repeat(100)},'x'.repeat(80)],
 ['Search bounded context',{source:'usda',source_id:'123',name:'Not the selected query',search_query:' y'.repeat(100)},'y'.repeat(1)+' y'.repeat(39)+' '],
]) test('prepare query repair: '+label,async()=>{
 const x=setup();x.c.reviewFood=food;
 const p=x.c.startPersonalFoodEdit();
 const body=JSON.parse(x.calls.at(-1).body);
 x.pending.at(-1).reject(new Error('synthetic transport stop'));await p;
 assert.equal(body.fdc_id,123,'query repair must retain exact FDC identity');
 assert.equal(body.query,query);assert.ok(body.query.length<=80);
});
test('personal saved version does not infer acquisition query from renamed name',async()=>{
 const x=setup();x.c.reviewFood={source:'user',source_id:'123',name:'My renamed food',personal_version:{provider:'usda',fdc_id:123}};
 const p=x.c.startPersonalFoodEdit();const body=JSON.parse(x.calls.at(-1).body);
 x.pending.at(-1).reject(new Error('synthetic transport stop'));await p;
 assert.deepEqual(body,{fdc_id:123});
});

test('actual Recent and Edit listeners dispatch exact USDA with catalog-name context',async()=>{
 const x=setup();const listeners=new Map();
 for(const selector of ['#food-search-results','#review-edit-food']) x.$(selector).addEventListener=(type,fn)=>listeners.set(selector,fn);
 vm.runInContext(src.match(/    function startFoodEdit\(\) \{[\s\S]*?(?=    function cancelFoodEdit)/)[0],x.c);
 vm.runInContext(src.match(/    \$\('#food-search-results'\)\.addEventListener\('click', event => \{[\s\S]*?\n    \}\);/)[0],x.c);
 vm.runInContext(src.match(/    \$\('#review-edit-food'\)\.addEventListener\('click', startFoodEdit\);/)[0],x.c);
 x.$('#food-search-results').__foods=[{id:7,source:'usda',source_id:'123',name:'Synthetic potatoes'}];
 listeners.get('#food-search-results')({target:{closest:s=>s==='button[data-food-index]'?{dataset:{foodIndex:'0'}}:null}});
 const pending=listeners.get('#review-edit-food')();
 const request=x.calls.at(-1);x.pending.at(-1).reject(new Error('synthetic transport stop'));await pending;
 assert.equal(request.url,'/api/foods/usda/prepare');
 assert.deepEqual(JSON.parse(request.body),{fdc_id:123,query:'Synthetic potatoes'});
 assert.equal(x.calls.some(call=>call.method==='PUT'||call.url.includes('/nutrition/')),false);
});


test('management USDA Save completes management, never reopens Add; actual Save listener retains review protocol',async()=>{
 const x=setup();x.c.foodManagement={generation:1};x.c.finishFoodManagement=saved=>{x.c.finished=saved};
 x.$('#review-save-edit').addEventListener=(t,f)=>{x.c.saveClick=f};
 vm.runInContext(src.match(/    async function saveFoodEdit\(\) \{[\s\S]*?(?=    async function submitReview)/)[0],x.c);
 vm.runInContext(src.match(/    \$\('#review-save-edit'\)\.addEventListener\('click', saveFoodEdit\);/)[0],x.c);
 await edit(x);await review(x);const p=x.c.saveClick();x.pending.at(-1).resolve(savedResult(x));await p;
 assert.equal(x.c.finished,true);assert.equal(x.c.opened,undefined);assert.equal(x.calls.some(v=>v.method==='PUT'||v.url.includes('/nutrition/')),false);
});
