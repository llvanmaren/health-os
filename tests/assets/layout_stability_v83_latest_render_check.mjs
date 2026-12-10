// Executable latest-render contract for Nutrition retry/re-entry (issue #196).
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const app = fs.readFileSync(new URL('../../app/static/app.js', import.meta.url), 'utf8');
const savedSrc = app.split('async function loadSavedMeals() {', 2)[1].split('\n    }', 1)[0];
const recipesSrc = app.split('async function loadRecipes() {', 2)[1].split('\n    }', 1)[0];

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

const pending = [];
const savedRenders = [];
const recipeRenders = [];
const context = {
  savedMealsRequestId: 0,
  recipesRequestId: 0,
  authViewGeneration: 7,
  logoutPending: false,
  // Slice 4 deliberately suppresses list replacement while either reuse
  // mutation owns an unresolved request. This race harness starts both owners
  // idle so it still isolates latest-render request ownership.
  savedMealOperation: null,
  recipeLogOperation: null,
  $: selector => ({ checked: selector.includes('archived') ? false : undefined }),
  api: () => { const item = deferred(); pending.push(item); return item.promise; },
  renderSavedMeals: rows => savedRenders.push(rows[0]?.name),
  renderRecipes: rows => recipeRenders.push(rows[0]?.name),
};
vm.createContext(context);
vm.runInContext(`async function loadSavedMeals() {${savedSrc}\n    }\nasync function loadRecipes() {${recipesSrc}\n    }`, context);

const oldSaved = context.loadSavedMeals();
const newSaved = context.loadSavedMeals();
pending[1].resolve({ templates: [{ name: 'new saved meal' }] });
await newSaved;
pending[0].resolve({ templates: [{ name: 'stale saved meal' }] });
await oldSaved;
assert.deepEqual(savedRenders, ['new saved meal'], 'older saved-meal response must not overwrite the newest render');

const oldRecipe = context.loadRecipes();
const newRecipe = context.loadRecipes();
pending[3].resolve({ recipes: [{ name: 'new recipe' }] });
await newRecipe;
pending[2].resolve({ recipes: [{ name: 'stale recipe' }] });
await oldRecipe;
assert.deepEqual(recipeRenders, ['new recipe'], 'older recipe response must not overwrite the newest render');

const oldSessionSaved = context.loadSavedMeals();
context.authViewGeneration += 1;
pending[4].resolve({ templates: [{ name: 'prior session meal' }] });
await oldSessionSaved;
assert.deepEqual(savedRenders, ['new saved meal'], 'prior-session saved-meal response must not render');

const oldSessionRecipe = context.loadRecipes();
context.logoutPending = true;
pending[5].resolve({ recipes: [{ name: 'logged-out recipe' }] });
await oldSessionRecipe;
assert.deepEqual(recipeRenders, ['new recipe'], 'logged-out recipe response must not render');

console.log('PWA v83 Nutrition latest-render race contract passed');
