"""No-browser causal driver tests: execute the actual two meal-action blocks.

The small details/keyboard double models native summary toggles, not rendering,
network or browser acceptance. Hosted Chromium remains the integration gate.
"""
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / 'scripts/hosted_nutrition.py'


class Details:
    def __init__(self, page, name, opened):
        self.page, self.name, self.open = page, name, opened

    def evaluate(self, expression):
        assert expression == 'e => e.open'
        return self.open

    def locator(self, selector):
        if selector == '.food-entry':
            return self
        assert selector == ':scope > summary'
        return self

    def focus(self):
        self.page.focused = self

    def click(self):
        self.open = not self.open


class Page:
    def __init__(self, width, broken_keyboard=False):
        self.focused = None
        self.broken_keyboard = broken_keyboard
        self.meals = {name: Details(self, name, width >= 1024) for name in ('Lunch', 'Dinner')}
        self.daily = Details(self, 'Daily', False)
        self.keyboard = self

    def locator(self, selector):
        if selector == '.nutrition-day-details > summary' or selector == '.nutrition-day-details':
            return self.daily
        for name, meal in self.meals.items():
            if selector == f'[data-meal-key="{name}"]':
                return meal
        raise AssertionError(selector)

    def press(self, key):
        assert key == 'Enter' and self.focused is not None
        if not self.broken_keyboard:
            self.focused.open = not self.focused.open


class Expect:
    def __init__(self, details):
        self.details = details

    def to_have_attribute(self, key, value):
        assert (key, value) == ('open', '')
        assert self.details.open

    def to_contain_text(self, text):
        # Like Playwright's text matcher, this does not imply visibility.
        # run_block independently requires the final meal state to be open.
        assert text in ('Synthetic unknown bowl', 'Synthetic disclosure integration')


def run_block(width, block, *, initial=None, broken_keyboard=False):
    import textwrap
    source = SOURCE.read_text()
    if block == 'disclosure':
        code = source.split("                        result['stage'] = 'disclosure'\n", 1)[1]
        code = code.split("                        result['stage'] = 'review'", 1)[0]
    else:
        code = source.split("                        dinner = page.locator('[data-meal-key=\"Dinner\"]')", 1)[1]
        code = "                        dinner = page.locator('[data-meal-key=\"Dinner\"]')" + code
        code = code.split('                        assert app.rows(DATE) == rows', 1)[0]
    page = Page(width, broken_keyboard)
    name = 'Lunch' if block == 'disclosure' else 'Dinner'
    if initial is not None:
        page.meals[name].open = initial
    record = {}
    exec(textwrap.dedent(code), {'page': page, 'width': width, 'expect': Expect,
                                'record': record, 'capture': lambda name: None})
    assert page.meals[name].open
    if block == 'disclosure':
        assert record['disclosure'] is True and page.daily.open


@pytest.mark.parametrize('block', ['disclosure', 'reload'])
@pytest.mark.parametrize('width', [390, 1440])
def test_actual_driver_opens_meals_from_responsive_initial_state(width, block):
    run_block(width, block)


@pytest.mark.parametrize('block', ['disclosure', 'reload'])
@pytest.mark.parametrize('width', [390, 1440])
def test_driver_rejects_wrong_initial_state_instead_of_adapting(width, block):
    with pytest.raises(AssertionError):
        run_block(width, block, initial=width < 1024)


@pytest.mark.parametrize('width', [390, 1440])
def test_disclosure_still_requires_working_keyboard_toggle(width):
    with pytest.raises(AssertionError):
        run_block(width, 'disclosure', broken_keyboard=True)
