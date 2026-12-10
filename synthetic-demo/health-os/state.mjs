export const catalog=[
{name:'Greek yogurt & berries',kcal:280,protein:26,carbs:32,fat:5,source:'Personal food · demo'},
{name:'Eggs on sourdough',kcal:360,protein:22,carbs:35,fat:15,source:'Personal food · demo'},
{name:'Chicken rice bowl',kcal:620,protein:46,carbs:72,fat:16,source:'Personal recipe · demo'},
{name:'Flat white',kcal:110,protein:6,carbs:10,fat:5,source:'Manual entry · demo'},
{name:'Banana',kcal:105,protein:1,carbs:27,fat:0,source:'Catalog example · demo'}];
export function freshState(){return {meals:{Breakfast:structuredClone(catalog.slice(0,2)),Lunch:structuredClone(catalog.slice(2,4)),Dinner:[],Snacks:[]},undo:null};}
export function totals(s){return Object.values(s.meals).flat().reduce((t,f)=>{for(const k of Object.keys(t)) t[k]+=f[k]??0;return t;},{kcal:0,protein:0,carbs:0,fat:0});}
export function addFood(s,f,meal,portion=1){if(!s.meals[meal]||!Number.isFinite(portion)||portion<=0||portion>10)throw Error('Choose a portion between 0.1 and 10.');s.undo=structuredClone(s.meals); const food={...f};for(const k of ['kcal','protein','carbs','fat'])food[k]=f[k]===null?null:Math.round(f[k]*portion);s.meals[meal].push(food);}
export function undoLast(s){if(s.undo){s.meals=s.undo;s.undo=null;}}
export function freshWorkout(){return {active:0,paused:false,finished:false,startedAt:Date.now(),pausedAt:null,pauseMs:0,restUntil:0,restPaused:0,undo:null,exercises:[{name:'Bench press',detail:'Barbell · 3 sets × 6–8 reps',target:3,kg:70,reps:8,sets:[]},{name:'Chest-supported row',detail:'Dumbbell · 3 sets × 8–10 reps',target:3,kg:24,reps:10,sets:[]},{name:'Incline dumbbell press',detail:'Dumbbell · 3 sets × 8–10 reps',target:3,kg:22,reps:10,sets:[]},{name:'Lat pulldown',detail:'Cable · 3 sets × 10–12 reps',target:3,kg:45,reps:12,sets:[]}]};}
export function logSet(w,kg,reps,now=Date.now()){if(w.paused||w.finished||!Number.isFinite(kg)||kg<0||kg>500||!Number.isInteger(reps)||reps<1||reps>100)throw Error('Use 0–500 kg and 1–100 whole reps.');w.undo=structuredClone({exercises:w.exercises,active:w.active,restUntil:w.restUntil,pauseMs:w.pauseMs});const e=w.exercises[w.active];e.sets.push({kg,reps});w.restUntil=now+90000;}
export function undoSet(w){if(w.undo){const prior=w.undo;w.exercises=prior.exercises;w.active=prior.active;w.restUntil=prior.restUntil?prior.restUntil+w.pauseMs-(prior.pauseMs??w.pauseMs):0;w.restPaused=w.paused?Math.max(0,Math.ceil((w.restUntil-w.pausedAt)/1000)):0;w.undo=null;}}
export function restRemaining(w,now=Date.now()){return w.paused?w.restPaused:Math.max(0,Math.ceil((w.restUntil-now)/1000));}

// Validate the entire synthetic snapshot before restoring either half, including undo.
export function validSavedState(s){
 const object=x=>x!==null&&typeof x==='object'&&!Array.isArray(x);
 const finite=x=>Number.isFinite(x)&&x>=0;
 const text=x=>typeof x==='string'&&x.length<=500;
 const food=f=>object(f)&&text(f.name)&&text(f.source)&&['kcal','protein','carbs','fat'].every(k=>finite(f[k]));
 const meals=m=>object(m)&&Object.keys(m).length===4&&['Breakfast','Lunch','Dinner','Snacks'].every(k=>Array.isArray(m[k])&&m[k].every(food));
 const set=x=>object(x)&&finite(x.kg)&&x.kg<=500&&Number.isInteger(x.reps)&&x.reps>=1&&x.reps<=100;
 const fixtures=freshWorkout().exercises;
 const exercises=es=>Array.isArray(es)&&es.length===4&&es.every((e,i)=>object(e)&&['name','detail','target','kg','reps'].every(k=>e[k]===fixtures[i][k])&&Array.isArray(e.sets)&&e.sets.every(set));
 const active=a=>Number.isInteger(a)&&a>=0&&a<4;
 if(!object(s)||s.version!==1||!object(s.diary)||!meals(s.diary.meals)||(s.diary.undo!==null&&!meals(s.diary.undo)))return false;
 const w=s.workout;
 if(!object(w)||!active(w.active)||!exercises(w.exercises)||typeof w.paused!=='boolean'||typeof w.finished!=='boolean'||!['startedAt','pauseMs','restUntil','restPaused'].every(k=>finite(w[k]))||!(w.paused?finite(w.pausedAt):w.pausedAt===null)||(w.finished&&!finite(w.finishedElapsed)))return false;
 const u=w.undo;
 // Earlier version-1 snapshots had no rest metadata; preserve their set undo.
 return u===null||(object(u)&&active(u.active)&&exercises(u.exercises)&&((u.restUntil===undefined&&u.pauseMs===undefined)||(finite(u.restUntil)&&finite(u.pauseMs))));
}
