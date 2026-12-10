// PWA v83 slow-network hydration recovery contract.
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const app=fs.readFileSync(new URL('../../app/static/app.js',import.meta.url),'utf8');
const signature='function beginAppInitialHydration(username, requestId = statusRequestId, generation = authViewGeneration) {';
const src=app.split(signature,2)[1].split('    // >>> WEIGHT_EXPLORER_INTEGRATION',1)[0];
const cls=()=>{const s=new Set();return{add:x=>s.add(x),remove:x=>s.delete(x),contains:x=>s.has(x)}};
const appCard={classList:cls(),setAttribute(){},removeAttribute(){}};
const els={
 '#app-hydration-status':{hidden:true},'#app-hydration-message':{textContent:''},'#app-hydration-retry':{hidden:true},
 '#nutrition-panel':{classList:cls(),setAttribute(){},removeAttribute(){}},'#nutrition-hydration-status':{hidden:true},
 '#nutrition-hydration-message':{textContent:''},'#nutrition-hydration-retry':{hidden:true},
};
const timers=[];let cleared=0;
const c={appCard,$:s=>els[s],showApp(){},HYDRATION_RECOVERY_DELAY_MS:8000,
 appHydrationRecoveryTimer:null,nutritionHydrationRecoveryTimer:null,logoutPending:false,
 authViewGeneration:1,statusRequestId:1,nutritionInitialHydrationRequestId:1,nutritionInitialHydrationComplete:false,
 appHydrationRetryFocusPending:false,nutritionHydrationRetryFocusPending:false,restoreHydrationRetryFocus(){},
 setTimeout(fn,ms){timers.push({fn,ms});return timers.length},clearTimeout(){cleared++}};
vm.createContext(c);
vm.runInContext([signature+src,
 'this.beginAppInitialHydration=beginAppInitialHydration;','this.finishAppInitialHydration=finishAppInitialHydration;',
 'this.beginNutritionInitialHydration=beginNutritionInitialHydration;','this.finishNutritionInitialHydration=finishNutritionInitialHydration;'].join('\n'),c);
c.beginAppInitialHydration('owner');
assert.equal(els['#app-hydration-retry'].hidden,true);assert.equal(timers[0].ms,8000);
c.finishAppInitialHydration();assert.equal(cleared,1);
c.beginAppInitialHydration('owner');timers[0].fn();
assert.equal(appCard.classList.contains('is-initial-hydrating'),true);assert.equal(els['#app-hydration-retry'].hidden,true);
timers[1].fn();
assert.equal(els['#app-hydration-retry'].hidden,false);assert.match(els['#app-hydration-message'].textContent,/still loading/i);
assert.equal(appCard.classList.contains('is-initial-hydrating'),false);
c.finishAppInitialHydration();assert.equal(els['#app-hydration-retry'].hidden,true);
c.beginNutritionInitialHydration();assert.equal(timers[2].ms,8000);c.finishNutritionInitialHydration();assert.equal(cleared,2);
c.beginNutritionInitialHydration();timers[2].fn();
assert.equal(els['#nutrition-panel'].classList.contains('is-initial-hydrating'),true);assert.equal(els['#nutrition-hydration-retry'].hidden,true);
timers[3].fn();assert.equal(els['#nutrition-hydration-retry'].hidden,false);
assert.equal(els['#nutrition-panel'].classList.contains('is-initial-hydrating'),false);
assert.equal(c.nutritionInitialHydrationComplete,true);
c.finishNutritionInitialHydration();assert.equal(els['#nutrition-hydration-retry'].hidden,true);
console.log('PWA v83 hydration recovery contract passed');
