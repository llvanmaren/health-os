import fs from 'node:fs';import vm from 'node:vm';import assert from 'node:assert/strict';
// This check talks to the real app over HTTP. `tests/quality/node_http_fixture.py`
// stands up the authenticated loopback bridge and hands its child SYNTHETIC_URL;
// quality.yml always runs the whole tests/assets loop inside it. Invoked bare,
// every api() call used to resolve against "undefined" and the run died at an
// opaque call-count assertion, so the bridge is now started here instead of
// being assumed. Nothing below is relaxed: the fixture is the same one CI uses.
if (!process.env.SYNTHETIC_URL) {
  const {spawnSync} = await import('node:child_process');
  const {fileURLToPath} = await import('node:url');
  const fixture = fileURLToPath(new URL('../quality/node_http_fixture.py', import.meta.url));
  const interpreter = process.env.HEALTH_OS_PYTHON
    || (process.env.VIRTUAL_ENV ? `${process.env.VIRTUAL_ENV}/bin/python` : 'python3');
  const run = spawnSync(interpreter, [fixture, '--', process.execPath, fileURLToPath(import.meta.url)],
    {stdio: 'inherit'});
  if (run.error) {
    console.error(`could not start ${fixture} with ${interpreter}: ${run.error.message}`);
    console.error('set HEALTH_OS_PYTHON to an interpreter that can import the app');
    process.exit(2);
  }
  process.exit(run.status === null ? 1 : run.status);
}
const src=fs.readFileSync('app/static/app.js','utf8');const els=new Map();const $=s=>{if(!els.has(s)){const cls=new Set();els.set(s,{value:'',textContent:'',innerHTML:'',disabled:false,classList:{add:x=>cls.add(x),remove:x=>cls.delete(x),contains:x=>cls.has(x),toggle:(x,b)=>b?cls.add(x):cls.delete(x)},querySelectorAll:()=>[],focus(){},setAttribute(){},before(){}})}return els.get(s)};
const calls=[];let lose=true;
const api=async(url,o={})=>{calls.push({url,...o});const r=await fetch(process.env.SYNTHETIC_URL+url,{...o,headers:{'Content-Type':'application/json'}});const data=await r.json();if(!r.ok)throw Object.assign(new Error(JSON.stringify(data)),{status:r.status});if(lose&&url.endsWith('/personal-version')){lose=false;throw new Error('response dropped after real commit')}return data};
const c={$,JSON,Number,console,setTimeout,clearTimeout,crypto:globalThis.crypto,authViewGeneration:1,logoutPending:false,catalogAdd:null,reviewEditing:false,reviewCustom:false,reviewFromLabel:false,reviewCnf:false,reviewFood:{source:'usda',source_id:'123'},navigator:{onLine:true},escapeHtml:s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;'),setValue:(s,v)=>$(s).value=v,setMessage:(s,v)=>$(s).textContent=v,api,clearCatalogAdd(){},syncReviewCommitContext(){},restoreReviewLayout(){},openReview(f,o){c.reviewFood=f;c.opened=o},REVIEW_CUSTOM_MAP:JSON.parse('[]')};
vm.createContext(c);vm.runInContext(src.match(/const REVIEW_CUSTOM_MAP = (\[[\s\S]*?\]);/)[0]+';this.REVIEW_CUSTOM_MAP=REVIEW_CUSTOM_MAP;',c);
// Load the real catalog-edit ownership dependency, not a no-op lifecycle stub.
// This isolated HTTP protocol harness still stubs modal rendering/openReview;
// native focus, layout and return-from-edit wiring have separate browser coverage.
const editLifecycleStart=src.indexOf('    let catalogEditDraft = null;');
const editLifecycleEnd=src.indexOf('    function clearCatalogAdd(',editLifecycleStart);
assert.ok(editLifecycleStart>=0 && editLifecycleEnd>editLifecycleStart);
vm.runInContext(src.slice(editLifecycleStart,editLifecycleEnd),c);
vm.runInContext(src.match(/\/\/ >>> PERSONAL_FOOD_EDITOR\n([\s\S]*?)\/\/ <<< PERSONAL_FOOD_EDITOR/)[1],c);
await c.startPersonalFoodEdit();$('#review-name-input').value='My potatoes';$('#review-protein-input').value='20';$('#review-sugar-input').value='0';await c.savePersonalFoodEdit();assert.equal(calls.length,2);await c.savePersonalFoodEdit();const frozen=calls.at(-1);await c.savePersonalFoodEdit();assert.deepEqual(calls.at(-1),frozen);assert.match($('#personal-food-save-confirmation').textContent,/Saved my version\. Not added/);assert.equal(c.reviewFood.personal_version.revision,1);
const saved=c.reviewFood;
// Exercise the actual shipped single-item Add input against real review and commit routes.
vm.runInContext(src.match(/function catalogAddInput\(\) \{[\s\S]*?\n    \}/)[0],c);
$('#review-date').value='2026-10-12';$('#review-meal').value='Lunch';$('#review-quantity').value='100';$('#review-unit').value='g';$('#review-notes-input').value='';
const {date,...payload}=c.catalogAddInput();assert.equal(payload.items[0].expected_personal_revision,1);
const reviewed=await api(`/api/nutrition/${date}/batch-review`,{method:'POST',body:JSON.stringify(payload)});assert.equal(reviewed.entries[0].protein_g,20);
const body=JSON.stringify({...payload,review_fingerprint:reviewed.review_fingerprint,idempotency_key:'synthetic-ui-first-add'});const result=await api(`/api/nutrition/${date}/batch`,{method:'POST',body});assert.equal(result.ids.length,1);
await c.startPersonalFoodEdit();$('#review-protein-input').value='50';await c.savePersonalFoodEdit();await c.savePersonalFoodEdit();assert.equal(c.reviewFood.id,saved.id);assert.equal(c.reviewFood.personal_version.revision,2);
const replay=await api(`/api/nutrition/${date}/batch`,{method:'POST',body});assert.equal(replay.duplicate,true);assert.deepEqual(replay.ids,result.ids);
console.log('real HTTP: prepare → review → dropped committed Save → exact retry → explicit reviewed Add → later Save → Add replay passed');
