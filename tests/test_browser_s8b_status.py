"""S8b semantic colours and truthful goal labels, synthetic data only."""
import pytest
from playwright.sync_api import expect

from tests.test_browser_session_expiry_v70 import browser, shell_server  # noqa: F401
from tests.test_browser_workout_previous_provenance import _page


def token_matches(locator, prop, token):
    return locator.evaluate("""(n, args) => {
      const probe = document.createElement('span');
      probe.style[args[0]] = `var(${args[1]})`; n.parentElement.append(probe);
      const matches = getComputedStyle(n)[args[0]] === getComputedStyle(probe)[args[0]];
      probe.remove(); return matches;
    }""", [prop, token])


@pytest.mark.parametrize('scheme', ['light', 'dark'])
def test_workout_and_nutrition_status_colours(browser, shell_server, scheme):  # noqa: F811
    page, _ = _page(browser, shell_server)
    try:
        page.emulate_media(color_scheme=scheme)
        page.evaluate("""() => {
          exerciseLibrary = [{name:'Synthetic press', last_session_sets:[{set_index:1,weight_kg:50,reps:8}], best_weight_kg:60,best_e1rm_kg:80}];
          addExerciseGroup('Synthetic press',2);
          setWorkoutWeightInputFromKg(document.querySelector('.set-weight'),65);
          document.querySelector('.set-reps').value='8';
        }""")
        page.locator('.done-set').first.click()
        page.wait_for_timeout(250)  # Wait for the existing button background transition.
        # Ink (design sprint slice 1, owner decision 2026-11-12) reverses
        # Ledger slice 3: green means done, so a completed set's tick and its
        # set index are --success with a --success-ink check again.
        assert token_matches(page.locator('.set-done .done-set'), 'backgroundColor', '--success')
        assert token_matches(page.locator('.set-done .done-set'), 'color', '--success-ink')
        assert not token_matches(page.locator('.set-done .done-set'), 'backgroundColor', '--accent')
        # S35 (spec §3.3, declared re-point): a done row's wells lose their
        # fill and read as plain ink numerals; a set still to do keeps the
        # --surface-2 well. Unticking restores it.
        assert page.locator('.set-done .set-weight').evaluate("n => getComputedStyle(n).backgroundColor") == 'rgba(0, 0, 0, 0)'
        assert token_matches(page.locator('.set-done .set-weight'), 'color', '--ink')
        assert token_matches(page.locator('.set-row:not(.set-done) :is(.set-weight, .set-reps):not(:focus)').first, 'backgroundColor', '--surface-2')
        # Form controls do not inherit word-spacing on their own; the body's
        # .06em word space (the "Log food" fix) has to reach buttons and inputs.
        spacing = page.evaluate("""() => [document.body, document.querySelector('.set-done .done-set'),
          document.querySelector('.set-weight'), document.querySelector('#start-workout')]
          .map(n => n && getComputedStyle(n).wordSpacing)""")
        assert spacing[0] not in (None, '0px', 'normal'), spacing
        assert spacing[1:] == [spacing[0]] * 3, spacing
        expect(page.locator('.set-pr').first).to_be_visible()
        assert token_matches(page.locator('.set-pr').first, 'color', '--success')
        page.evaluate("""() => ['up','hold'].forEach(kind => {
          const chip=document.createElement('span'); chip.className=`signal-${kind}`;
          chip.textContent=kind; document.querySelector('.exercise-block').append(chip);
        })""")
        for kind in ('up', 'hold'):
            chip = page.locator(f'.signal-{kind}').last
            assert token_matches(chip, 'color', f'--signal-{kind}-fg')
            assert token_matches(chip, 'backgroundColor', f'--signal-{kind}-bg')
        for calories, protein, calorie_class, protein_class in [
            (1200, 80, '', ''), (1200, 150, '', 'is-goal-met'),
            (2200, 180, 'is-goal-met', 'is-goal-met'),
            (2199.6, 150, 'is-goal-met', 'is-goal-met'),
            (2199.5, 149.9, '', ''), (2200.1, 180, 'is-over', 'is-goal-met'),
        ]:
            # S39: the Nutrition tab renders the same summary component as Today.
            for panel, energy, macro in [('overview', '#overview-panel .today-energy', '#overview-panel .today-macro'), ('nutrition', '#nutrition-dashboard .today-energy', '#nutrition-dashboard .today-macro')]:
                # This is a renderer contract: expose its panel without starting
                # unrelated asynchronous navigation loaders over the synthetic data.
                page.evaluate("panel => document.querySelectorAll('.tab-panel').forEach(n => n.classList.toggle('hidden', n.id !== panel + '-panel'))", panel)
                page.evaluate("""([calories,protein]) => {
                  const data={nutrition:nutrientRecordFromValues({calories,protein_g:protein,carbs_g:100,fat_g:40}),goals:{calorie_target:2200,protein_target_g:150}};
                  renderTodayNutrition(data); renderNutritionDashboard(data);
                }""", [calories, protein])
                root = page.locator(energy)
                p = page.locator(macro).first
                assert root.evaluate('(n,c)=>n.classList.contains(c)', calorie_class or 'is-goal-met') == bool(calorie_class)
                assert p.evaluate('(n)=>n.classList.contains("is-goal-met")') == bool(protein_class)
                if protein_class:
                    expect(p.locator('.goal-status')).to_be_visible()
                    expect(p).to_contain_text('Protein goal met')
                    assert token_matches(p.locator('.goal-status'), 'color', '--success')
                    assert token_matches(p.locator('.today-macro-track > span, .nutrition-calorie-progress > span'), 'backgroundColor', '--success')
                if calorie_class:
                    expect(root.locator('.goal-status')).to_be_visible()
                    # S37/S39: both say "N over" beside "of 2,200 kcal" (spec §4).
                    expect(root).to_contain_text('Goal hit' if calorie_class == 'is-goal-met' else ' over')
                    token = '--success' if calorie_class == 'is-goal-met' else '--signal-hold-fg'
                    assert token_matches(root.locator('.goal-status'), 'color', token)
                    if panel == 'nutrition':
                        fill = root.locator('.today-calorie-track > span')
                        assert token_matches(fill, 'backgroundColor', token)
                    else:
                        # Ledger slice 2 retires Today's calorie ring. The day's
                        # energy is the 44px number; its goal state is carried by
                        # the --goal-color sentence asserted just above and by the
                        # macro bars, so colour is still never the only signal.
                        assert root.locator('.today-ring-copy strong').evaluate(
                            'n => parseFloat(getComputedStyle(n).fontSize) >= 40')
                elif panel == 'nutrition':
                    # In range, the calorie fill is ink on its grey track, never
                    # the track's own grey (it read as an empty bar).
                    fill = root.locator('.today-calorie-track > span')
                    assert token_matches(fill, 'backgroundColor', '--ink')
                    assert fill.evaluate('n => getComputedStyle(n).backgroundColor !== getComputedStyle(n.parentElement).backgroundColor')
                assert page.locator('.today-macro.is-over, .today-macro:not(:first-child).is-goal-met').count() == 0
        ratios = page.evaluate(r"""() => {
          const rgb = token => {const n=document.createElement('i');n.style.color=`var(${token})`;document.body.append(n);const c=getComputedStyle(n).color.match(/[\d.]+/g).slice(0,3).map(Number);n.remove();return c;};
          const lum = c => c.map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
          return ['--success','--signal-hold-fg'].map(t=>{const a=lum(rgb(t)),b=lum(rgb('--surface'));return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);});
        }""")
        assert min(ratios) >= 4.5, ratios
    finally:
        page.close()
