import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const source=fs.readFileSync('app/static/app.js','utf8');
const fn=source.match(/function defaultMealForNow\(\) \{[\s\S]*?\n    \}/)[0];
for (const [hour, meal] of [[0,'Breakfast'],[10,'Breakfast'],[11,'Lunch'],[14,'Lunch'],[15,'Dinner'],[19,'Dinner'],[20,'Snacks'],[23,'Snacks']]) {
 const c={Date:class {getHours(){return hour;}}};vm.createContext(c);vm.runInContext(fn,c);
 assert.equal(c.defaultMealForNow(),meal);
}
console.log('Time-of-day meal boundaries passed');

const previous=source.match(/async function loadPreviousMealActions\(date, owns\) \{[\s\S]*?\n    \}/)[0];
const pending=[], appended=[];
const c={Date,api:path=>new Promise(resolve=>pending.push({path,resolve})),
 localDateYmd:date=>date.toISOString().slice(0,10),
 // S39: the shortcut is appended to the Add food sheet's slot, only for a meal
 // whose diary row is the empty-meal row (Breakfast here).
 $:selector=>selector==='#finder-repeat-yesterday'?{append:button=>appended.push(button),replaceChildren(){}}:selector.includes('Breakfast')?{}:null,
 document:{createElement:()=>({dataset:{}})}};
vm.createContext(c);vm.runInContext(previous,c);
let owned=true;
const late=c.loadPreviousMealActions('2026-03-01',()=>owned);
assert.equal(pending[0].path,'/api/nutrition/2026-02-28/entries');
owned=false;pending.shift().resolve({date:'2026-02-28',meals:{Breakfast:{entries:[{id:1}]}}});await late;
assert.equal(appended.length,0,'stale auth/date owner cannot append a shortcut');
owned=true;
const fresh=c.loadPreviousMealActions('2026-03-01',()=>owned);
pending.shift().resolve({date:'2026-02-28',meals:{Breakfast:{entries:[{id:1},{id:2}]}}});await fresh;
assert.equal(appended.length,1);
assert.equal(appended[0].textContent,"Repeat yesterday's breakfast");
assert.equal(appended[0].dataset.targetDate,'2026-03-01');
console.log('Previous-day shortcuts: owned read, date boundary, whole meal passed');

const open=source.match(/async function openPreviousMealReview\(button\) \{[\s\S]*?\n    \}/)[0];
const nodes=new Map();const $=key=>{if(!nodes.has(key))nodes.set(key,{value:'2026-03-01',classList:{contains:()=>false},focus(){focused++;},scrollIntoView(){}});return nodes.get(key);};
let finish, focused=0, modal=false;
const r={$,logoutPending:false,copySubmitting:false,copySubmitted:false,authViewGeneration:1,copyReviewSequence:0,copyPreviewPlan:null,
 resetCopyPreview(){r.copyReviewSequence++;},syncCopyMealFields(){},
 previewCopy(){r.copyReviewSequence++;return new Promise(resolve=>{finish=()=>{r.copyPreviewPlan={};resolve();};});},
 document:{querySelector:()=>modal?{}:null}};
vm.createContext(r);vm.runInContext(open,r);
const opening=r.openPreviousMealReview({dataset:{sourceDate:'2026-02-28',targetDate:'2026-03-01',repeatMeal:'Breakfast'}});
modal=true;finish();await opening;
assert.equal(focused,0,'a delayed repeat preview must not steal focus from another modal');
console.log('Repeat review modal focus ownership passed');
