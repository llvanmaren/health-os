"""S24 — what the shipped page actually says (B11 + B17 + B15).

Native Chromium against the synthetic loopback server of
``test_browser_weight_explorer``: real reads, real weigh-ins, no substituted
styles. The weekly-review payload is intercepted only where a state the seeded
instance cannot be in is the thing under test (the first-run card).
"""
from datetime import timedelta

from app.clock import server_today
from test_browser_weight_explorer import weight_page, weight_server  # noqa: F401
from tests.browser_bounds import bounded

# en-GB abbreviates September as "Sept", which is the label the page draws.
EN_GB_MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                'Jul', 'Aug', 'Sept', 'Oct', 'Nov', 'Dec')


def _today_tab(page):
    page.click('[data-target="overview-panel"]')


# --------------------------------------------------------------------------- #
# B11 — the exploration charts sit behind one row
# --------------------------------------------------------------------------- #

def test_the_exploration_charts_sit_behind_one_row(weight_page):  # noqa: F811
    page, _ = weight_page
    page.locator('.coaching-details > summary').click()
    exploration = page.locator('#trends-exploration')
    assert exploration.is_visible()
    # The row is readable closed — its heading, its window and its load state —
    # and the five charts are what it hides (designer 4, investor 5).
    assert 'More recorded measurements' in page.inner_text('#trends-exploration-heading')
    assert not page.locator('#trends-exploration .exploration-grid').is_visible()
    assert not page.locator('#explore-body-plot').is_visible()
    assert exploration.evaluate('node => node.open') is False
    page.locator('#trends-exploration > summary').click()
    page.wait_for_function(
        "() => document.querySelector('#trends-exploration').dataset.state === 'ready'"
    )
    assert page.locator('#trends-exploration .exploration-grid').is_visible()
    assert page.locator('#explore-body-plot svg').count() == 1
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


# --------------------------------------------------------------------------- #
# B17 — the Weight row says what changed, in words
# --------------------------------------------------------------------------- #

def test_the_weight_row_states_the_change_since_the_first_recorded_weigh_in(weight_page):  # noqa: F811
    page, _ = weight_page
    _today_tab(page)
    page.wait_for_function("() => document.querySelector('#today-weigh-detail').textContent !== ''")
    line = page.inner_text('#today-weigh-detail')
    # The fixture seeds 80.0 kg at -120 days rising to 81.1 kg today, so the
    # review's eight-week chart starts at the -50 day weigh-in (80.3 kg) and
    # the row's own first line quotes the latest (81.1 kg): up 0.8 kg.
    opened = server_today() - timedelta(days=50)
    start = f'{opened.day} {EN_GB_MONTHS[opened.month - 1]}'
    assert line == f'Up 0.8 kg since {start}', (line, start)
    assert '81.1 kg' in page.inner_text('#today-weigh-status')
    # A plain status refresh re-states the row; it must not blank the line it
    # did not compute.
    page.evaluate(bounded('() => loadStatus()'))
    page.wait_for_timeout(200)
    assert page.inner_text('#today-weigh-detail') == line


# --------------------------------------------------------------------------- #
# B17 — Recent meals and the exercise count
# --------------------------------------------------------------------------- #

def test_recent_meals_lead_with_the_food_and_one_exercise_is_singular(weight_page):  # noqa: F811
    page, _ = weight_page
    base = page.url.rstrip('/')
    login = page.request.post(base + '/api/auth/login',
                              data={'username': 'owner', 'password': 'correct horse battery staple'})
    headers = {'X-CSRF-Token': login.json()['csrf_token']}
    today = server_today().isoformat()
    assert page.request.post(
        base + f'/api/nutrition/{today}/entries', headers=headers,
        data={'date': today, 'meal': 'Lunch', 'food_name': 'Synthetic olive oil', 'calories': 120},
    ).ok
    assert page.request.post(
        base + '/api/workouts', headers=headers,
        data={'date': today, 'title': 'Synthetic Upper A',
              'sets': [{'exercise': 'Synthetic row', 'set_index': 1, 'reps': 8, 'weight_kg': 30}]},
    ).ok
    page.reload()
    page.wait_for_selector('#app-card:not(.hidden)')
    # The recent-meals read is deferred while Today is hidden and performed on
    # the way back to it, so ask for Today before reading the card.
    _today_tab(page)
    page.wait_for_function(
        "() => document.querySelector('.today-recent-meals ul') !== null"
    )
    row = page.locator('.today-recent-meals li').first
    assert row.locator('strong').inner_text() == 'Synthetic olive oil'
    assert 'Lunch' in row.inner_text()
    page.click('[data-target="workouts-panel"]')
    page.wait_for_function(
        "() => document.querySelector('#workout-history .list-meta')?.textContent.includes('exercise')"
    )
    history = page.inner_text('#workout-history')
    assert '1 exercise' in history and '1 exercises' not in history, history


# --------------------------------------------------------------------------- #
# B15 — the first review is one card
# --------------------------------------------------------------------------- #

def test_a_first_run_review_is_one_sentence_not_six_unavailable_numbers(weight_page):  # noqa: F811
    page, _ = weight_page
    payload = page.request.get(page.url.rstrip('/') + '/api/coaching/weekly-review').json()
    payload['cut_review'] = {
        'has_reviewed_week': False, 'food_days': 0, 'verdict': None, 'missing':
            ['Log weight 2+ times next week', 'Log food on 4+ days'],
        'weight_chart': {'unit': 'kg', 'weeks': 8, 'trend_days': 7, 'points': []},
        'key_lifts': [],
    }
    page.route('**/api/coaching/weekly-review?*', lambda route: route.fulfill(json=payload))
    page.evaluate(bounded('() => loadWeeklyReview()'))
    page.wait_for_function(
        "() => document.querySelector('.cut-review-first-run') !== null"
    )
    card = page.inner_text('.cut-review-first-run')
    assert 'Log weight twice and food on four days to get your first review' in card
    for negative in ('Not enough weigh-ins', 'No protein goal set', 'Average kcal unavailable',
                     'No calorie goal set', '/7 days logged', 'Not enough data this week'):
        assert negative not in card, (negative, card)
    # One card: no three-section grid, no chart, no pace rail.
    assert page.locator('.cut-review-grid').count() == 0
    assert page.locator('.cut-review-chart').count() == 0
    assert page.locator('#today-weekly-review').is_hidden()
