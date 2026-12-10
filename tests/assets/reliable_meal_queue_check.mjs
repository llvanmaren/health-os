import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import { test } from 'node:test';
const src=fs.readFileSync('app/static/app.js','utf8');
function setup() {
 const nutrient=src.match(/\/\/ >>> NUTRIENT_KNOWLEDGE_UI\n([\s\S]*?)\/\/ <<< NUTRIENT_KNOWLEDGE_UI/);
 const block=src.match(/\/\/ >>> MEAL_DRAFT\n([\s\S]*?)\/\/ <<< MEAL_DRAFT/);
 assert.ok(nutrient,'shipped nutrient presentation helpers exist');
 assert.ok(block,'shipped in-memory reviewed meal queue exists');
 const els=new Map();let active=null;const $=s=>{if(!els.has(s)){const cls=new Set();els.set(s,{value:'',textContent:'',innerHTML:'',disabled:false,scrollTop:0,classList:{add:x=>cls.add(x),remove:x=>cls.delete(x),contains:x=>cls.has(x),toggle:(x,b)=>b?cls.add(x):cls.delete(x)},setAttribute(){},querySelectorAll(){return []},focus(){active=s}})}return els.get(s)};
 const calls=[];const responses=[];
 const c={$,console,Number,JSON,structuredClone,authViewGeneration:1,logoutPending:false,reviewSubmitting:false,catalogAdd:null,foodManagement:null,
  updateTodayActionLabels(){},
  reviewFood:{id:1,name:'Synthetic <food>',source:'user',calories_kcal:100,protein_g:10,review_fingerprint:'a'.repeat(64)},reviewCustom:false,reviewEditing:false,reviewCnf:false,reviewFromLabel:false,
  currentFinderMode:'search',navigator:{onLine:true},document:{activeElement:$('#origin')},
  newIdempotencyKey:()=>`batch-key-${calls.length}-synthetic`,
  escapeHtml:x=>String(x).replaceAll('<','&lt;'),sourceLabel:x=>x,macroLine:x=>`${x.calories} kcal`,fmtNutrient:x=>String(x),
  resolveGramsClient:(q,u,s)=>Number(q)*(u==='serving'?s:1),scaleNutrientsClient:(f,g)=>({calories:Math.round(f.calories_kcal*g/100)}),
  setMessage:(s,m)=>$(s).textContent=m,setFoodCaptureActiveModal(){},stopScanner(){},
  foodCaptureFocus:{openFinder(){},closeReview:()=>$('#origin'),transitionToReview(){},closeFinder(){}},
  closeFoodReview(){ $('#food-review-modal').classList.add('hidden') },
  openReview(food){c.reviewFood=food},loadNutritionDiary:async()=>{},loadStatus:async()=>{},setValue:(s,v)=>$(s).value=v,
  api:(path,options)=>{calls.push({path,body:JSON.parse(options.body)});return new Promise((resolve,reject)=>responses.push({resolve,reject}))}};
 vm.createContext(c);vm.runInContext(src.match(/\/\/ >>> TODAY_DATE_HELPERS\n([\s\S]*?)\/\/ <<< TODAY_DATE_HELPERS/)[1],c);
 // S26/B10: a cleared meal list falls back to the shipped clock default, not a hardcoded Lunch.
 vm.runInContext(src.slice(src.indexOf('function defaultMealForNow()'), src.indexOf('// Client-side mirror of the server serving math')),c);vm.runInContext(nutrient[1]+'\n'+block[1]+'\nthis.draft=()=>mealDraft;',c);
 $('#review-date').value='2026-01-15';$('#review-meal').value='Lunch';$('#review-quantity').value='100';$('#review-unit').value='g';$('#review-notes-input').value='test';
 $('#food-search-input').value='oats';$('#finder-search-mode').scrollTop=123;
 return {c,$,calls,responses,active:()=>active};
}
async function reviewed(x){x.c.addReviewToMealDraft();const p=x.c.showMealDraftReview();x.responses.at(-1).resolve({date:'2026-01-15',meal:'Lunch',review_fingerprint:'b'.repeat(64),entries:[{food_name:'Synthetic <food>',source:'user',serving:'100 g',calories:100,notes:'test'}],totals:{calories:100}});await p;}
test('queue changes only memory, preserves finder query/scroll/focus and duplicates',()=>{const x=setup();x.c.rememberMealFinder();x.c.addReviewToMealDraft();x.c.addReviewToMealDraft();assert.equal(x.calls.length,0);assert.equal(x.c.draft().items.length,2);assert.equal(x.$('#food-search-input').value,'oats');assert.equal(x.$('#finder-search-mode').scrollTop,123);assert.equal(x.active(),'#origin')});
test('bounded 20 catalog-only foods and explicit destination',()=>{const x=setup();for(let i=0;i<21;i++)x.c.addReviewToMealDraft();assert.equal(x.c.draft().items.length,20);assert.match(x.$('#review-message').textContent,/20/);x.c.clearMealDraft();x.c.reviewFood.id=null;x.c.addReviewToMealDraft();assert.equal(x.c.draft().items.length,0)});
test('review server totals, escaped food, one atomic commit and double-submit lock',async()=>{const x=setup();await reviewed(x);assert.match(x.$('#meal-draft-items').innerHTML,/&lt;food>/);const a=x.c.submitMealDraft();const b=x.c.submitMealDraft();assert.equal(x.calls.filter(r=>r.path.endsWith('/batch')).length,1);assert.equal(x.c.draft().busy,true);x.responses.at(-1).resolve({ids:[41],diary:{date:'2026-01-15'}});await Promise.all([a,b]);assert.equal(x.c.draft().items.length,0)});
test('ambiguous response retains exact operation key and body on retry',async()=>{const x=setup();await reviewed(x);const a=x.c.submitMealDraft();x.responses.at(-1).reject(new Error('lost response'));await a;const first=x.calls.at(-1);x.c.removeMealDraftItem(0);assert.equal(x.c.draft().items.length,1,'ambiguous outcome blocks editing');const b=x.c.submitMealDraft();assert.deepEqual(x.calls.at(-1),first);x.responses.at(-1).resolve({ids:[41],duplicate:true,diary:{date:'2026-01-15'}});await b});
test('edit/remove invalidates final review and preserves separate items',async()=>{const x=setup();await reviewed(x);x.c.editMealDraftItem(0);x.$('#review-quantity').value='200';x.c.addReviewToMealDraft();assert.equal(x.c.draft().items.length,1);assert.equal(x.c.draft().items[0].quantity,200);assert.equal(x.c.draft().review,null);x.c.removeMealDraftItem(0);assert.equal(x.c.draft().items.length,0)});
test('offline remains draft-only, reconnect does not submit',async()=>{const x=setup();x.c.navigator.onLine=false;x.c.addReviewToMealDraft();await x.c.showMealDraftReview();await x.c.submitMealDraft();assert.equal(x.calls.length,0);assert.match(x.$('#meal-draft-message').textContent,/offline|draft/i);x.c.navigator.onLine=true;x.c.syncMealDraft();assert.equal(x.calls.length,0)});
test('auth clear rejects pending review and wipes private DOM',async()=>{const x=setup();x.c.addReviewToMealDraft();const p=x.c.showMealDraftReview();x.c.clearMealDraft();x.c.authViewGeneration++;x.responses.at(-1).resolve({review_fingerprint:'b'.repeat(64),entries:[{food_name:'private'}],totals:{}});await p;assert.equal(x.c.draft().items.length,0);assert.equal(x.$('#meal-draft-items').innerHTML,'')});
test('changed catalog conflict releases editing for re-review without retrying writes',async()=>{const x=setup();await reviewed(x);const p=x.c.submitMealDraft();x.responses.at(-1).reject(Object.assign(new Error('Food 1 changed. Review again.'),{status:409}));await p;assert.equal(x.c.draft().review,null);assert.equal(x.c.draft().submitted,null);assert.equal(x.calls.filter(r=>r.path.endsWith('/batch')).length,1)});
test('queue transitions retain the original capture opener for final dismissal',()=>{
 const x=setup();
 const shared=fs.readFileSync('app/static/shared-primitives.js','utf8');
 const focus=shared.match(/\/\/ >>> FOOD_CAPTURE_FOCUS_MANAGER\n([\s\S]*?)\/\/ <<< FOOD_CAPTURE_FOCUS_MANAGER/)[1];
 vm.runInContext(focus+';this.foodCaptureFocus=new FoodCaptureFocusManager();',x.c);
 x.c.foodCaptureFocus.openFinder(x.$('#launch'));
 x.c.rememberMealFinder();
 x.c.foodCaptureFocus.transitionToReview();
 x.c.closeFoodReview=()=>x.c.foodCaptureFocus.closeReview();
 x.c.addReviewToMealDraft();
 assert.equal(x.c.foodCaptureFocus.closeFinder(),x.$('#launch'));
});
