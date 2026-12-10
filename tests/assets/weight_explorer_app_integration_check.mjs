// Real app initializer and real module; missing delivery must not abort the shell.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const moduleSource = fs.readFileSync(new URL('../../app/static/weight-explorer.js', import.meta.url), 'utf8');
const initializer = app.slice(app.indexOf('    const weightExplorer ='), app.indexOf('    function switchTab('));
function shell(withModule) {
  const controls = new Map();
  const control = id => { if (!controls.has(id)) controls.set(id, {textContent:'private', hidden:false, replaceChildren(){this.textContent='';}, addEventListener(){}}); return controls.get(id); };
  const ranges = [30,90].map(days => ({disabled:false, dataset:{weightDays:String(days)}, addEventListener(){}, setAttribute(){}}));
  const root = {dataset:{}, querySelector:control, querySelectorAll:()=>ranges, addEventListener(){}};
  let generation = 1;
  const requests = [];
  const c = {console, Date, AbortController, nutrientView: () => ({value:null}), localDateYmd:()=> '2026-10-12', authViewGeneration:1, logoutPending:false,
    appCard:{classList:{contains:()=>false}}, document:{querySelector:s=>s==='#weight-explorer'?root:{classList:{contains:()=>false}}},
    api:path=>new Promise(resolve=>requests.push({path,resolve}))};
  c.window=c; vm.createContext(c);
  if(withModule) vm.runInContext(moduleSource,c);
  vm.runInContext(initializer+'\nthis.explorer=weightExplorer; this.followingSentinel=true;',c);
  return {c, root, controls, requests, ranges};
}
const missing=shell(false);
assert.equal(missing.c.followingSentinel,true);
await missing.c.explorer.load();
await missing.c.explorer.load();
assert.equal(missing.requests.length,0);
assert.ok(missing.ranges.every(b=>b.disabled));
assert.equal(missing.controls.get('#weight-explorer-retry').hidden,true);
assert.equal(missing.root.dataset.state,'unavailable');
assert.match(missing.controls.get('#weight-explorer-summary').textContent,/unavailable/i);
missing.c.explorer.clear();
assert.equal(missing.controls.get('#weight-explorer-summary').textContent,'');
// Missing optional delivery still permits both independent authenticated reads.
Object.assign(missing.c, {historyRequestId:0, renderTabState(){}});
const historyBlock=app.split('// >>> TRENDS_HISTORY')[1].split('// <<< TRENDS_HISTORY')[0];
vm.runInContext(historyBlock,missing.c);
const historyLoad=missing.c.loadHistory();
assert.deepEqual(missing.requests.map(r=>r.path),['/api/history?limit=8','/api/activity-calendar']);
missing.c.authViewGeneration++;
missing.requests.forEach(r=>r.resolve({}));
await historyLoad; // Real ownership guard discards both superseded private payloads.
for (const seam of ['weightExplorer.clear();', 'weightExplorer.load();', "window.addEventListener('pagehide', () => weightExplorer.clear());", 'if (event.persisted) weightExplorer.load();']) assert.ok(app.includes(seam));
const real=shell(true);
const pending=real.c.explorer.load();
assert.equal(real.requests.length,1);
assert.match(real.requests[0].path,/^\/api\/weights\?/);
real.c.authViewGeneration++;
real.requests[0].resolve({measurements:[]});
await pending;
assert.notEqual(real.root.dataset.state,'empty','stale generation must not render');
real.c.explorer.clear();
const fresh=real.c.explorer.load();
const request=real.requests.at(-1);
const params=new URL(request.path,'https://synthetic.invalid').searchParams;
request.resolve({complete:true,start:params.get('start'),end:params.get('end'),measurements:[]});
await fresh;
assert.equal(real.root.dataset.state,'empty','real module must render current-generation empty data');
real.c.explorer.clear();
assert.equal(real.root.dataset.state,'idle');
console.log('weight explorer real app integration and unavailable delivery passed');
