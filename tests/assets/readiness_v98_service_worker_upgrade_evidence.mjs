import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import vm from 'node:vm';
import { execFileSync } from 'node:child_process';
import { CACHE_NAME as oldCache, COMMIT, FILE_SHA256, TREE } from './readiness_v98_fixture.mjs';

const V99_COMMIT='8cebcf4dc2740389cb0a73e9c111c2b4074a252b';
const V99_TREE='497382ac0d88d3cd2185c74abe39ebef5a37d556';
const V99_WORKER_SHA256='ade50a006b66c055d2f6f8fcb299c2476d30096a02329bd380f72f8078eccc59';
const oldAssets=['/','/static/styles.css?v=98','/static/label-capture.js?v=98','/static/meal-photo.js?v=98','/static/four-week-training-proposal.js?v=98','/static/vision-review.js?v=98','/static/shared-primitives.js?v=98','/static/app.js?v=98','/static/manifest.webmanifest','/static/icon.svg','/static/scanner.js','/static/vendor/zxing/zxing-0.21.3.min.js'];
const newAssets=oldAssets.map(path=>path.includes('?v=98')?path.replace('?v=98','?v=99'):path);
const git=(...args)=>execFileSync('git',args,{cwd:new URL('../..',import.meta.url),encoding:null});
const sha=bytes=>crypto.createHash('sha256').update(bytes).digest('hex');
assert.equal(git('rev-parse',`${COMMIT}^{tree}`).toString().trim(),TREE);
for(const [path,digest] of Object.entries(FILE_SHA256)) assert.equal(sha(git('show',`${COMMIT}:${path}`)),digest,path);
assert.equal(git('rev-parse',`${V99_COMMIT}^{tree}`).toString().trim(),V99_TREE);
const sourceBytes=git('show',`${V99_COMMIT}:app/static/service-worker.js`);
assert.equal(sha(sourceBytes),V99_WORKER_SHA256);
const source=sourceBytes.toString();
assert.match(source,/personal-health-os-v99/); assert.doesNotMatch(source,/personal-health-os-v98/);
function runtime(fail=false){
 const stores=new Map([[oldCache,new Set(oldAssets)]]),handlers=new Map(); let installed=[],claimed=false;
 const caches={open:async name=>({addAll:async items=>{installed=[...items];if(fail)throw new Error('interrupted');stores.set(name,new Set(items));}}),keys:async()=>[...stores.keys()],delete:async key=>stores.delete(key),match:async request=>{const url=new URL(request.url);const key=url.pathname+url.search;for(const [cache,items] of stores)if(items.has(key))return{cache,path:key};}};
 const self={location:{origin:'https://health.test'},skipWaiting(){},clients:{claim(){claimed=true}},addEventListener:(type,fn)=>handlers.set(type,fn)};
 vm.runInNewContext(source,{self,caches,URL,Promise,Set,fetch:async()=>{throw new Error('offline')}});
 return{stores,handlers,get installed(){return installed},get claimed(){return claimed}};
}
async function life(state,type){let pending;state.handlers.get(type)({waitUntil:p=>{pending=p}});return pending}
async function request(state,path,method='GET'){let pending;state.handlers.get('fetch')({request:{method,url:`https://health.test${path}`},respondWith:p=>{pending=p}});return pending}
const state=runtime();await life(state,'install');assert.deepEqual(state.installed,newAssets);await life(state,'activate');assert.equal(state.claimed,true);assert.deepEqual([...state.stores.keys()],['personal-health-os-v99']);
for(const path of newAssets)assert.deepEqual(await request(state,path),{cache:'personal-health-os-v99',path});
assert.equal(await request(state,'/api/readiness?date=2060-01-10'),undefined);assert.equal(await request(state,'/api/readiness','PUT'),undefined);assert.equal(await request(state,'/static/app.js?v=98'),undefined);
const interrupted=runtime(true);await assert.rejects(life(interrupted,'install'),/interrupted/);assert.ok(interrupted.stores.has(oldCache));
console.log(`immutable v98 to v99 upgrade: ${newAssets.length} shell assets passed`);
