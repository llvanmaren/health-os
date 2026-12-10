"""Presentation successor: preserve actual Today actions and truth contracts."""
from pathlib import Path
from html.parser import HTMLParser

import pytest

TODAY_START = '/* Today compact monochrome:'
TODAY_END = '/* Settings personal library; no diary intent. */'


def today_styles(stylesheet):
    """Bound both compact and desktop Today rules, not unrelated later sections."""
    for marker in (TODAY_START, TODAY_END):
        assert stylesheet.count(marker) == 1, f'Expected unique section marker: {marker}'
    start = stylesheet.index(TODAY_START)
    end = stylesheet.index(TODAY_END)
    assert start < end, 'Today section markers are out of order'
    return stylesheet[start:end]


def assert_today_styles_scoped(stylesheet):
    css = today_styles(stylesheet)
    assert '#nutrition-panel' not in css and 'input[type="date"]' not in css
    return css


STATIC = Path(__file__).resolve().parents[1] / 'app/static'

class Tree(HTMLParser):
    def __init__(self):
        super().__init__(); self.stack=[]; self.ids={}; self.ancestry={}
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs); id=attrs.get('id')
        if id:
            assert id not in self.ids, id
            self.ids[id]=(tag,attrs); self.ancestry[id]=tuple(self.stack)
        if tag not in ('input','img','meta','link','br','hr','source'):
            self.stack.append(id or tag)
    def handle_endtag(self,tag):
        if self.stack:self.stack.pop()

def test_compact_today_retains_all_entrypoints_and_visible_feedback():
    s=(STATIC/'index.html').read_text(); t=Tree();t.feed(s)
    for id in ('today-log-food','today-start-workout','open-readiness','today-log-weigh'):
        assert t.ids[id][0]=='button' and t.ids[id][1]['type']=='button'
        assert 'today-details' not in t.ancestry[id]
    for id in ('today-status-error','today-status-recovery','readiness-completion','today-now','readiness-sheet'):
        assert 'today-details' not in t.ancestry[id]
    for id in ('today-plan','today-coach','weekly-today-strip','status-summary'):
        assert 'today-details' in t.ancestry[id]
    assert t.ids['today-details'][0]=='details'
    assert 'open' not in t.ids['today-details'][1]
    assert s.index('id="today-log-food"') < s.index('id="today-start-workout"') < s.index('id="open-readiness"')

def test_compact_today_changes_only_scoped_styles_and_preserves_nutrient_presenter():
    stylesheet = (STATIC / 'styles.css').read_text()
    css = assert_today_styles_scoped(stylesheet)
    assert '#overview-panel #today-log-food .day-loop-action' in css
    assert ':focus-visible' in css
    # Ledger folded the per-section `#overview-panel *` reduced-motion copy into
    # the sheet's one global block, which says strictly more (it also swaps the
    # count-up pseudo element for the real value). Today still honours the
    # setting; the declaration simply has one home now.
    global_reduced = stylesheet.split('@media (prefers-reduced-motion: reduce) {', 1)[1].split('\n}\n', 1)[0]
    assert '*, *::before, *::after' in global_reduced
    assert 'animation: none !important' in global_reduced
    assert '#overview-panel *, #overview-panel *::before' not in stylesheet
    js=(STATIC/'app.js').read_text()
    assert "compactNutrientMarkup(nutrition, ['calories', 'protein_g'], { status: false })" in js
    assert "nutrientGoalView(nutrition, 'calories', goals.calorie_target)" in js
    assert "'No food logged today'" in js
    assert 'No weekly target set' in js


@pytest.mark.parametrize('selector', ['#nutrition-panel', 'input[type="date"]'])
@pytest.mark.parametrize('anchor', [
    '#overview-panel { gap: 12px;',
    '#overview-panel :focus-visible { outline: 2px solid var(--focus); outline-offset: 3px; }',
    '@media (min-width: 64rem) and (hover: hover) {',
    TODAY_END,
])
def test_today_scope_rejects_forbidden_styles_through_last_today_block(selector, anchor):
    stylesheet = (STATIC / 'styles.css').read_text()
    assert stylesheet.count(anchor) == 1
    mutation = f'{selector} {{ color: red; }}\n'
    mutated = stylesheet.replace(anchor, mutation + anchor, 1)
    with pytest.raises(AssertionError):
        assert_today_styles_scoped(mutated)


@pytest.mark.parametrize('selector', ['#nutrition-panel', 'input[type="date"]'])
def test_today_scope_ignores_identical_forbidden_styles_in_later_section(selector):
    stylesheet = (STATIC / 'styles.css').read_text()
    mutated = stylesheet.replace(TODAY_END, TODAY_END + f'\n{selector} {{ color: red; }}', 1)
    assert assert_today_styles_scoped(mutated) == today_styles(stylesheet)


@pytest.mark.parametrize('marker', [TODAY_START, TODAY_END])
@pytest.mark.parametrize('replacement', ['', '{marker}{marker}'])
def test_today_scope_requires_present_unique_delimiters(marker, replacement):
    stylesheet = (STATIC / 'styles.css').read_text()
    mutated = stylesheet.replace(marker, replacement.format(marker=marker), 1)
    with pytest.raises(AssertionError, match='Expected unique section marker'):
        today_styles(mutated)


def test_today_scope_rejects_reversed_delimiters():
    with pytest.raises(AssertionError, match='out of order'):
        today_styles(TODAY_END + TODAY_START)
