"""Source guard supplements viewport browser checks; not an iOS renderer claim."""
import pathlib
import re
import os

CSS = (pathlib.Path(os.environ.get('DATE_SOURCE_ROOT', pathlib.Path(__file__).parents[1])) / 'app/static/styles.css').read_text()


def test_native_date_has_explicit_shrinkable_border_boundary():
    rule = re.search(r'#nutrition-date,\s*#body-date\s*\{([^}]+)\}', CSS)
    assert rule, 'native date needs an explicit boundary independent of UA sizing'
    for declaration in ['display: block', 'box-sizing: border-box', 'width: 100%', 'min-inline-size: 0', 'max-inline-size: 100%']:
        assert declaration in rule.group(1)
    assert '#nutrition-date::-webkit-date-and-time-value' in CSS
    assert '#body-date::-webkit-date-and-time-value' in CSS


def test_nutrition_action_aligns_to_field_not_label_group():
    rules = re.findall(r'#nutrition-panel \.nutrition-primary-card\s*\{([^}]+)\}', CSS)
    alignments = [re.search(r'align-items:\s*([^;]+)', rule).group(1) for rule in rules if 'align-items:' in rule]
    assert alignments and alignments[-1] == 'end'
