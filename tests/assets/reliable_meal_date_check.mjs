import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const src=fs.readFileSync('app/static/app.js','utf8');
function extract(name) { const start=src.indexOf(`    ${name}`); assert.ok(start>=0,name); const end=src.indexOf('\n    function ',start+5); const asyncEnd=src.indexOf('\n    async function ',start+5); return src.slice(start,Math.min(...[end,asyncEnd].filter(x=>x>=0))); }
const nutrientBlock=src.split('// >>> NUTRIENT_KNOWLEDGE_UI',2)[1].split('// <<< NUTRIENT_KNOWLEDGE_UI',1)[0];
const elements=new Map();
const $=s=>{if(!elements.has(s))elements.set(s,{value:'',innerHTML:'',textContent:'',classList:{contains:()=>false}});return elements.get(s)};
$('#nutrition-date').value='2026-01-01';
const pending=[]; const rendered=[];
const c={$,today:'2026-01-03',localDateYmd:()=> '2026-01-03',logoutPending:false,authViewGeneration:1,nutritionDiaryRequestId:0,
 api:path=>new Promise((resolve,reject)=>pending.push({path,resolve,reject})),
 renderNutritionDiary:d=>{rendered.push(['diary',d.date]);$('#nutrition-diary').innerHTML=JSON.stringify(d)},
 loadPreviousMealActions: () => {}, renderNutritionDashboard:d=>{rendered.push(['summary',d.today]);$('#nutrition-dashboard').innerHTML=JSON.stringify(d)},
 renderTabState(){},clearTabState(){},escapeHtml:x=>x,fmtNutrient:x=>String(x)};
vm.createContext(c);vm.runInContext(nutrientBlock,c);vm.runInContext(extract('async function loadNutritionDiary()'),c);
const first=c.loadNutritionDiary();
assert.equal(pending.length,2,'diary and summary both load for selected date');
assert.deepEqual(pending.map(x=>x.path).sort(),['/api/nutrition/2026-01-01/entries','/api/status?date=2026-01-01']);
$('#nutrition-date').value='2026-01-02';const second=c.loadNutritionDiary();
assert.equal($('#nutrition-dashboard').innerHTML,'','old summary concealed');
for(const p of pending.slice(2))p.resolve(p.path.startsWith('/api/status') ? (process.env.HEALTH_OS_SYNTHETIC_STATUS ? JSON.parse(process.env.HEALTH_OS_SYNTHETIC_STATUS) : {today:'2026-01-02',nutrition:{calories:222}}) : {date:'2026-01-02',meals:{},totals:{}});
await second;
for(const p of pending.slice(0,2))p.resolve(p.path.startsWith('/api/status') ? {today:'2026-01-01',nutrition:{calories:111}} : {date:'2026-01-01',meals:{},totals:{}});
await first;
assert.deepEqual(rendered,[['summary','2026-01-02'],['diary','2026-01-02']]);
assert.match($('#nutrition-selected-heading').textContent,/2026-01-02/);
$('#nutrition-date').value='2026-01-03';const third=c.loadNutritionDiary();
pending.at(-1).reject(new Error('offline'));pending.at(-2).resolve({date:'2026-01-03'});
await assert.rejects(third);
assert.equal($('#nutrition-dashboard').innerHTML,'');assert.equal($('#nutrition-diary').innerHTML,'');
const fourth=c.loadNutritionDiary();c.authViewGeneration++;
for(const p of pending.slice(-2))p.resolve({date:'2026-01-03'});await fourth;
assert.equal(rendered.length,2,'auth expiry suppresses late response');
const beforeBlank = pending.length;
$('#nutrition-date').value='';
const blank = c.loadNutritionDiary();
assert.equal(pending.length,beforeBlank,'blank selection must not silently load a different date');
await blank;
assert.equal($('#nutrition-dashboard').innerHTML,'');
assert.ok(!extract('async function loadStatus(').includes('renderNutritionDashboard(data)'),'Today response cannot overwrite selected summary');
// History uses the real friendly-date formatter and its local calendar helper.
vm.runInContext(extract('function localNoonFromYmd(')+extract('function friendlyDate(')+extract('function renderList(')+extract('function renderBodyMetricHistory(')+extract('function renderHistory('),Object.assign(c,{historyLists:$('#history'),latestHistory:{}}));
c.renderHistory({nutrition_days:[{date:'2026-01-01',source:'entries',calories:111,protein_g:1},{date:'2026-01-02',source:'summary',calories:222,protein_g:2}]});
assert.match($('#history').innerHTML,/data-action="open-nutrition-diary"[^>]*data-date="2026-01-01"/);
assert.doesNotMatch($('#history').innerHTML,/data-action="(?:edit|delete)-nutrition" data-date="2026-01-01"/);
assert.match($('#history').innerHTML,/data-action="edit-nutrition" data-date="2026-01-02"/);
assert.match($('#history').innerHTML,/data-action="delete-nutrition"[^>]*data-date="2026-01-02"/);
// Nutrition's first hydration awaits the refresh launched by loadStatus too.
let settleNutrition;
let statusSettled = false;
const statusContext = {
  logoutPending:false, statusRequestId:0, authViewGeneration:1, csrfToken:null,
  localDateYmd:()=> '2026-01-03', appCard:{classList:{contains:()=>false}},
  $:()=>({classList:{contains:()=>false}}),
  fetch:async()=>({status:200,ok:true,json:async()=>({user:{username:'synthetic'},csrf_token:'test'})}),
  api:async()=>({date:'2026-01-03'}), showApp(){},loadReadiness:async()=>{},loadSleepNights:async()=>{},
  // S19: the daily checklist is its own read inside the Today tab load.
  loadChecklist:async()=>{},
  loadNutritionDiary:()=>new Promise(resolve=>{settleNutrition=resolve}),
  updateTodayActionLabels(){},renderTodayStatusLoading(){},renderStatus(){},renderTodayStatus(){},
  loadCoachNote(){},loadTodayPlan(){},loadTodayWeeklyStrip(){},loadWeeklyReview: async () => {}, loadTodayRecentMeals:async()=>true,
  ownsTodayStatusRequest:(requestId,generation,contextDate)=>!statusContext.logoutPending&&requestId===statusContext.statusRequestId&&generation===statusContext.authViewGeneration&&contextDate===statusContext.localDateYmd(),
  finishTodayRetryFocus(){},renderTodayStatusError(){},beginTodayRetryFocus(){},
};
vm.createContext(statusContext);vm.runInContext(extract('async function loadStatus('),statusContext);
const statusLoad=statusContext.loadStatus().then(()=>{statusSettled=true});
await new Promise(resolve=>setImmediate(resolve));
assert.equal(statusSettled,false,'status hydration cannot finish before its selected-date refresh');
settleNutrition();await statusLoad;
assert.equal(statusSettled,true);
console.log('Reliable meal selected-date and history checks passed');
