"""Synthetic exercise history and existing RPE persistence for the lifter slice."""
from tests.test_api import client, auth_headers


def test_last_session_and_all_time_bests_are_distinct():
    headers = auth_headers()
    name = 'Lifter slice synthetic press'
    for date, sets in [('2026-01-01', [(100, 5), (90, 10)]), ('2026-01-02', [(80, 8)])]:
        response = client.post('/api/workouts', headers=headers, json={
            'date': date, 'title': 'Synthetic', 'sets': [
                {'exercise': name, 'set_index': i, 'weight_kg': kg, 'reps': reps, 'rpe': 8}
                for i, (kg, reps) in enumerate(sets, 1)]})
        assert response.status_code == 200
    exercise = next(e for e in client.get('/api/exercises').json()['exercises'] if e['name'] == name)
    assert exercise['last_session_sets'] == [{'set_index': 1, 'weight_kg': 80, 'reps': 8}]
    assert exercise['best_weight_kg'] == 100
    assert exercise['best_e1rm_kg'] == 120
    saved = client.get('/api/workouts/' + str(response.json()['id'])).json()
    assert saved['workout']['sets'][0]['rpe'] == 8


def test_future_dated_sets_are_not_previous_performance():
    headers = auth_headers()
    name = 'Lifter slice synthetic future press'
    for date, weight in [('2026-01-01', 50), ('2099-01-01', 100)]:
        response = client.post('/api/workouts', headers=headers, json={
            'date':date, 'title':'Synthetic dated history',
            'sets':[{'exercise':name,'set_index':1,'weight_kg':weight,'reps':8}]})
        assert response.status_code == 200
    exercise = next(e for e in client.get('/api/exercises').json()['exercises'] if e['name'] == name)
    assert exercise['last_session_sets'][0]['weight_kg'] == 50
    assert exercise['best_weight_kg'] == 50
    assert exercise['best_e1rm_kg'] == 63.3
    # The additive fields do not silently change older clients' contract.
    assert exercise['latest_sets'][0]['weight_kg'] == 100
