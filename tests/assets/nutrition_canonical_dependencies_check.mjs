import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import {test} from 'node:test';
const source=fs.readFileSync('app/static/app.js','utf8');
const block=source.match(/\/\/ >>> NUTRIENT_KNOWLEDGE_UI\n([\s\S]*?)\/\/ <<< NUTRIENT_KNOWLEDGE_UI/)[1];
const c=vm.createContext({fmtNutrient:v=>String(v),console});
vm.runInContext(block+'; this.ui={nutrientView,nutrientGoalView,nutrientPresentation,nutrientDisclosureMarkup,canonicalValue:typeof canonicalNutrientDisplayValue==="function"?canonicalNutrientDisplayValue:null,canonicalRecord:typeof canonicalDiaryDisplayRecord==="function"?canonicalDiaryDisplayRecord:null,entryDisclosure:typeof nutritionEntryDisclosureMarkup==="function"?nutritionEntryDisclosureMarkup:null,serving:typeof displayServing==="function"?displayServing:null};',c);
const u=c.ui; const fact=(v,k=1,x=0,z=0)=>({known_total:v,known_count:k,unknown_count:x,unverified_count:z,value:x||z?null:v});
// The workflow has no Python-generated environment; this fixture is checked
// against the actual backend by pytest. Explicit vectors retain their contract.
const vectors=JSON.parse(process.env.CANONICAL_NUTRIENT_VECTORS ?? fs.readFileSync(new URL('./nutrition_canonical_vectors.json',import.meta.url),'utf8'));
test('canonical display matches actual Python diary rounding including exact IEEE ties',()=>{
 assert.equal(typeof u.canonicalValue,'function','canonical display helper missing');
 for(const [key,v,expected] of vectors) assert.equal(u.canonicalValue(key,v),expected,`${key} ${v}`);
 for(const v of [null,undefined,-1,NaN,Infinity,'0']) assert.equal(u.canonicalValue('calories',v),null);
});
test('canonical aggregate display preserves zero unknown mixed unverified and input ownership',()=>{
 assert.equal(typeof u.canonicalRecord,'function','canonical record helper missing');
 const r={nutrient_knowledge:{calories:fact(0),protein_g:fact(null,0,1),carbs_g:fact(0.15,1,1),fat_g:fact(null,0,0,1)}};
 const before=JSON.stringify(r); const display=u.canonicalRecord(r);
 assert.equal(JSON.stringify(r),before); assert.notEqual(display,r);
 assert.equal(u.nutrientView(display,'calories').text,'0 kcal');
 assert.equal(u.nutrientView(display,'protein_g').state,'unknown');
 assert.equal(display.nutrient_knowledge.carbs_g.known_total,0.1);
 assert.equal(display.nutrient_knowledge.carbs_g.value,null);
 assert.equal(u.nutrientView(display,'carbs_g').state,'mixed');
 assert.equal(u.nutrientView(display,'fat_g').state,'unverified');
 assert.equal(u.nutrientGoalView(display,'carbs_g',20).available,false);
 assert.equal(u.canonicalRecord({calories:0}).calories,0);
});
test('coverage is explicitly nutrient data not a meal completeness or goal claim',()=>{
 const r={nutrient_knowledge:{calories:fact(0)}};
 assert.equal(u.nutrientPresentation(r,['calories']).status,'Nutrient data coverage: complete');
 const html=u.nutrientDisclosureMarkup(r,['calories'],'Daily',{aggregate:true,disclaimers:true});
 assert.match(html,/not whether every meal was logged or a goal was met/);
 assert.match(html,/Aggregate of logged entries · no single serving basis/);
 // The sentence belongs to the one screen-level line, not to every nested
 // meal and entry disclosure, which ask for no disclaimers at all.
 const nested=u.nutrientDisclosureMarkup(r,['calories'],'Lunch nutrient details',{aggregate:true});
 assert.doesNotMatch(nested,/not whether every meal was logged or a goal was met/);
 assert.doesNotMatch(nested,/Missing values are unknown, not zero/);
 assert.match(nested,/Aggregate of logged entries · no single serving basis/);
});
test('edit provenance keeps original portion and escapes source name',()=>{
 assert.equal(typeof u.entryDisclosure,'function','entry disclosure helper missing');
 const html=u.entryDisclosure({food_name:'<Food>',source:'<source>',serving:'current',original_serving:'<old>',user_corrected:true,nutrient_knowledge:{calories:fact(0)}},['calories']);
 assert.match(html,/&lt;Food&gt;/);assert.match(html,/&lt;source&gt;/);assert.match(html,/Original portion/);assert.match(html,/&lt;old&gt;/);assert.match(html,/original source retained/);assert.doesNotMatch(html,/serving basis: current/);
});
test('duplicate grams display is normalized without rewriting other serving descriptions',()=>{
 assert.equal(typeof u.serving,'function','serving display helper missing');
 assert.equal(u.serving(' 55.5 g (55.5 g) '),'55.5 g');
 assert.equal(u.serving('1 scoop (55.5 g)'),'1 scoop (55.5 g)');
 assert.equal(u.serving(null),'');
});
