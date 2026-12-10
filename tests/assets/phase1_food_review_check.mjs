import fs from 'node:fs';
import assert from 'node:assert/strict';
import { test } from 'node:test';

const html = fs.readFileSync('app/static/index.html', 'utf8');
const js = fs.readFileSync('app/static/app.js', 'utf8');

function count(source, value) {
  return source.split(value).length - 1;
}

test('catalog review owns one set of controls and one totals node', () => {
  for (const id of ['review-quantity', 'review-unit', 'confirm-food-review', 'review-add-button',
    'review-totals', 'review-per100', 'review-edit-food', 'review-catalog-details',
    'review-facts-body']) {
    assert.equal(count(html, `id="${id}"`), 1, id);
  }
  assert.equal(count(js, "$('#confirm-food-review').addEventListener('click', submitReview)"), 1);
  assert.equal(count(js, "$('#review-add-button').addEventListener('click', submitReview)"), 1);
});

test('catalog-only layout reparents, never clones, the existing reference controls', () => {
  const marker = js.slice(js.indexOf('// >>> CATALOG_ADD'), js.indexOf('// <<< CATALOG_ADD'));
  const configure = js.slice(js.indexOf('function configureCatalogReviewLayout()'),
    js.indexOf('const CATALOG_ADD_UNCERTAIN_MS'));
  const restore = js.slice(js.indexOf('function restoreReviewLayout()'),
    js.indexOf('function configureCatalogReviewLayout()'));
  assert.ok(configure.includes("reviewCatalogDetails.append(reviewFactsBody, $('#review-source-badge'), reviewPer100);"));
  // S26/B10: Amount/Unit then Meal/date then the quoted totals.
  assert.ok(configure.includes("$('#review-notes-details').before($('#review-totals'));"));
  assert.ok(!configure.includes("$('#review-destination-controls').before($('#review-totals'));"));
  assert.ok(restore.includes("$('.review-heading').append($('#review-source-badge'));"));
  assert.ok(configure.includes("$('#review-portion-controls').before(reviewEditFood);"));
  assert.ok(configure.includes('reviewCatalogDetails.open = false'));
  assert.ok(configure.includes("reviewCatalogDetails.classList.remove('hidden')"));
  assert.ok(!configure.includes('reviewCatalogDetails.append(reviewPer100, reviewEditFood)'));
  assert.ok(restore.includes("$('#review-portion-controls').before(reviewPer100, reviewEditFood);"));
  assert.ok(restore.includes('reviewCatalogDetails.open = false'));
  assert.ok(restore.includes("reviewCatalogDetails.classList.add('hidden')"));
  assert.doesNotMatch(marker, /cloneNode/);
  assert.doesNotMatch(js, /\.review-heading'\)\.after\(\$\('#review-totals'\)\)/);
});

test('reviewed input invalidation gates both Add controls on one server review', () => {
  const marker = js.slice(js.indexOf('// >>> CATALOG_ADD'), js.indexOf('// <<< CATALOG_ADD'));
  assert.match(marker, /owner\.review = null/);
  assert.match(marker, /CATALOG_ADD_PRIMARY\.disabled/);
  assert.match(marker, /CATALOG_ADD_SECONDARY\.disabled/);
  assert.match(marker, /reviewCatalogAdd\(\)/);
});
