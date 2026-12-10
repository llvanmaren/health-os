"""Source topology guard, not a Safari/iPhone renderer verdict."""
from pathlib import Path
import re
CSS = (Path(__file__).parents[1] / 'app/static/styles.css').read_text()


def test_reported_native_dates_have_final_explicit_appearance_and_paint_boundary():
    rule = re.search(r'#nutrition-date,\s*#body-date\s*\{([^}]+)\}', CSS)
    assert rule, 'targeted final native date boundary missing'
    for value in ['-webkit-appearance: none', 'appearance: none', 'box-sizing: border-box', 'inline-size: 100%', 'width: 100%', 'min-inline-size: 0', 'max-inline-size: 100%', 'overflow: hidden']:
        assert value in rule.group(1)
    # Today has later, unrelated responsive rules. The reported dates must
    # follow the Nutrition responsive/theme cascade, not all page media rules.
    nutrition_end = CSS.index('/* Today compact monochrome:')
    # Ledger folded the per-panel reduced-motion copies into one global block,
    # so the boundary this test anchors on is now the last Nutrition rule
    # before Today's own section rather than that media query.
    assert rule.start() > CSS.index('#nutrition-panel .nutrition-calories p strong')
    assert '#nutrition-date' not in CSS[nutrition_end:]
    assert '#body-date' not in CSS[nutrition_end:]
    assert '#nutrition-date::-webkit-date-and-time-value' in CSS
    assert '#body-date::-webkit-date-and-time-value' in CSS
    html = (Path(__file__).parents[1] / 'app/static/index.html').read_text()
    for id in ['nutrition-date', 'body-date']:
        assert re.search(fr'<input[^>]*id="{id}"[^>]*type="date"[^>]*required', html)
