/* S51: Light / Dark / System, chosen in Settings → Appearance.
 *
 * Loaded without `defer`, after the stylesheets in <head>, so it runs before
 * the body is parsed and the first frame already has the chosen theme (no
 * flash). The page CSP forbids inline scripts, which is why this is a file.
 *
 * styles.css keeps exactly one dark token block, `@media
 * (prefers-color-scheme: dark) { :root { … } }`, and it stays the entire dark
 * theme. A forced choice does not copy a single colour: it retargets that
 * block's media condition — `all` for Dark, `not all` for Light — and does the
 * same to the two theme-color <meta> tags. System puts the original
 * conditions back, so the OS setting (and Playwright's emulated
 * prefers-color-scheme) drives the theme exactly as before.
 *
 * Device preference only: localStorage, no API, nothing in /api/export.
 */
(function () {
  'use strict';
  var KEY = 'personal-health-os-theme';
  var CHOICES = ['light', 'dark', 'system'];
  var DARK_QUERY = /prefers-color-scheme:\s*dark/;
  var root = document.documentElement;
  var darkRules = null;
  var metas = null;

  function stored() {
    var value = null;
    try { value = localStorage.getItem(KEY); } catch (_) { value = null; }
    return value === 'light' || value === 'dark' ? value : 'system';
  }

  function findDarkRules() {
    if (darkRules && darkRules.length) return darkRules;
    var found = [];
    var sheets = document.styleSheets;
    for (var i = 0; i < sheets.length; i += 1) {
      var rules;
      try { rules = sheets[i].cssRules; } catch (_) { continue; }
      if (!rules) continue;
      for (var j = 0; j < rules.length; j += 1) {
        var media = rules[j].media;
        if (media && DARK_QUERY.test(media.mediaText)) found.push({ media: media, text: media.mediaText });
      }
    }
    // Remember the rules only once the stylesheet has produced them, so a
    // sheet that had not loaded yet is looked up again on the next call.
    if (found.length) darkRules = found;
    return found;
  }

  function findMetas() {
    if (metas) return metas;
    metas = [];
    var nodes = document.querySelectorAll('meta[name="theme-color"][media]');
    for (var i = 0; i < nodes.length; i += 1) {
      var media = nodes[i].getAttribute('media') || '';
      metas.push({ node: nodes[i], media: media, dark: DARK_QUERY.test(media) });
    }
    return metas;
  }

  function apply(choice) {
    var theme = CHOICES.indexOf(choice) >= 0 ? choice : 'system';
    root.setAttribute('data-theme', theme);
    var rules = findDarkRules();
    for (var i = 0; i < rules.length; i += 1) {
      var text = theme === 'dark' ? 'all' : theme === 'light' ? 'not all' : rules[i].text;
      if (rules[i].media.mediaText !== text) rules[i].media.mediaText = text;
    }
    var tags = findMetas();
    for (var k = 0; k < tags.length; k += 1) {
      var on = theme === 'system' ? null : (theme === 'dark') === tags[k].dark;
      tags[k].node.setAttribute('media', on === null ? tags[k].media : on ? 'all' : 'not all');
    }
    return theme;
  }

  function sync(current) {
    var theme = CHOICES.indexOf(current) >= 0 ? current : stored();
    var buttons = document.querySelectorAll('[data-theme-choice]');
    for (var i = 0; i < buttons.length; i += 1) {
      buttons[i].setAttribute('aria-pressed', String(buttons[i].getAttribute('data-theme-choice') === theme));
    }
    return theme;
  }

  function set(choice) {
    var theme = CHOICES.indexOf(choice) >= 0 ? choice : 'system';
    try {
      if (theme === 'system') localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, theme);
    } catch (_) {}
    apply(theme);
    sync(theme);
    return theme;
  }

  window.HealthOSTheme = Object.freeze({ key: KEY, stored: stored, apply: apply, set: set, sync: sync });
  apply(stored());
}());
