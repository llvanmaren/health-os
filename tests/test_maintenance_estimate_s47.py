"""S47: estimated maintenance calories in the weekly review.

Synthetic series only. The model is ``mean intake - least-squares weight trend x
7700 kcal/kg`` with a band of one slope standard error plus 5 % of intake,
rounded out to 50 kcal, and it is shown only with 14+ days, 80 %+ of them
calorie-complete and 6+ weigh-ins.
"""
import random
from datetime import date, timedelta

import pytest

from app import db
from app import maintenance_estimate as me
from app import nutrition_knowledge
from app import weekly_review as wr
from app.clock import server_today
from test_api import auth_headers, client

END = date(2030, 3, 10)  # a Sunday: the reviewed week's last day


def _day(offset):
    """The date ``offset`` days into the 28-day lookback (0 = first, 27 = END)."""
    return (END - timedelta(days=27 - offset)).isoformat()


def _food(offset, kcal, *, complete=True, source="entries"):
    fact = ({"known_total": kcal, "known_count": 1, "unknown_count": 0,
             "unverified_count": 0, "value": kcal} if complete else
            {"known_total": kcal, "known_count": 1, "unknown_count": 1,
             "unverified_count": 0, "value": None})
    return {"date": _day(offset), "source": source, "calories": kcal,
            "nutrient_knowledge": {"calories": fact}}


def _weight(offset, kg, row_id=1):
    return {"id": row_id, "date": _day(offset), "weight_kg": kg}


def _estimate(food, weights):
    return me.estimate_maintenance(food, weights, end=END.isoformat())


def _full_month(intake=2500.0, slope=-0.05, days=range(28)):
    food = [_food(i, intake) for i in days]
    weights = [_weight(i, 80 + slope * i) for i in days]
    return food, weights


# --------------------------------------------------------------------------- #
# Known series -> known estimate and band
# --------------------------------------------------------------------------- #

def test_exact_linear_series_gives_the_known_estimate_and_band():
    # 2500 kcal a day while losing 0.05 kg a day: 2500 + 0.05 x 7700 = 2885.
    # No scatter, so the slope's standard error is 0 and the band is the 5 %
    # logging allowance alone: 2885 +/- 125 = 2760-3010, rounded out to 50.
    result = _estimate(*_full_month())
    assert result["state"] == "estimated"
    assert result["window"] == {"start": _day(0), "end": END.isoformat(), "days": 28}
    assert (result["logged_days"], result["logged_share"], result["weigh_ins"]) == (28, 1.0, 28)
    assert result["average_intake_kcal"] == 2500
    assert result["trend_kg_per_week"] == pytest.approx(-0.35)
    assert result["trend_se_kg_per_week"] == pytest.approx(0, abs=1e-9)
    assert (result["trend_allowance_kcal"], result["logging_allowance_kcal"]) == (0, 125)
    assert (result["low_kcal"], result["high_kcal"]) == (2750, 3050)
    assert result["missing"] == []
    assert result["changes_targets"] is False


def test_gaining_series_puts_maintenance_below_intake():
    result = _estimate(*_full_month(intake=3000, slope=0.02))
    # 3000 - 0.02 x 7700 = 2846; +/- 150 -> 2696-2996 -> 2650-3000.
    assert (result["low_kcal"], result["high_kcal"]) == (2650, 3000)


def test_band_edges_are_rounded_outward_to_50():
    result = _estimate(*_full_month(intake=2437, slope=-0.031))
    assert result["low_kcal"] % 50 == 0 and result["high_kcal"] % 50 == 0
    central = 2437 + 0.031 * 7700
    assert result["low_kcal"] <= central - 2437 * 0.05 < result["low_kcal"] + 50
    assert result["high_kcal"] - 50 < central + 2437 * 0.05 <= result["high_kcal"]


# --------------------------------------------------------------------------- #
# Each gate fails on its own
# --------------------------------------------------------------------------- #

def test_days_gate_fails_alone_when_logging_started_ten_days_ago():
    food, weights = _full_month(days=range(18, 28))  # every day logged and weighed
    result = _estimate(food, weights)
    assert result["state"] == "not_enough_data"
    assert result["window"] == {"start": _day(18), "end": END.isoformat(), "days": 10}
    assert result["missing"] == [{"gate": "days", "have": 10, "need": 14, "of_days": None}]
    assert "low_kcal" not in result


def test_logged_days_gate_fails_alone_at_seventy_percent():
    food, weights = _full_month()
    # Drop food on three of every ten days: 70 % logged in every window.
    food = [item for index, item in enumerate(food) if index % 10 not in (1, 4, 7)]
    result = _estimate(food, weights)
    assert result["state"] == "not_enough_data"
    assert [m["gate"] for m in result["missing"]] == ["logged_days"]
    gate = result["missing"][0]
    assert gate["of_days"] == 14 and gate["need"] == 12 and gate["have"] < 12


def test_eighty_percent_is_inclusive():
    food, weights = _full_month(days=range(14, 28))
    # Exactly 14 days, 12 logged would be 85.7 %; drop to 11 of 14 = 78.6 %.
    short = [item for index, item in enumerate(food) if index not in (2, 6, 10)]
    assert _estimate(short, weights)["missing"][0]["gate"] == "logged_days"
    # 16 of 20 is exactly 80 %, and passes.
    food, weights = _full_month(days=range(8, 28))
    food = [item for index, item in enumerate(food) if index not in (1, 6, 11, 16)]
    result = _estimate(food, weights)
    assert result["state"] == "estimated"
    assert (result["window"]["days"], result["logged_days"]) == (20, 16)


def test_weigh_in_gate_fails_alone_with_five_weigh_ins():
    food, weights = _full_month()
    weights = [weights[i] for i in (0, 7, 14, 21, 27)]
    result = _estimate(food, weights)
    assert result["state"] == "not_enough_data"
    # Reported on the most recent 14 days: 14, 21 and 27 fall inside.
    assert result["missing"] == [{"gate": "weigh_ins", "have": 3, "need": 6, "of_days": None}]


def test_six_weigh_ins_is_enough():
    food, weights = _full_month()
    weights = [weights[i] for i in (14, 17, 19, 22, 25, 27)]
    assert _estimate(food, weights)["state"] == "estimated"


def test_nothing_recorded_misses_every_gate():
    result = _estimate([], [])
    assert result["state"] == "not_enough_data"
    assert result["window"] == {"start": None, "end": END.isoformat(), "days": 0}
    assert [m["gate"] for m in result["missing"]] == ["days", "logged_days", "weigh_ins"]
    assert result["missing"][1] == {"gate": "logged_days", "have": 0, "need": 12, "of_days": 0}


def test_incomplete_or_conflicting_days_are_not_logged_days():
    food, weights = _full_month()
    # Every other day's calories are incomplete (one food without calories).
    food = [_food(i, 2500, complete=i % 2 == 0) for i in range(28)]
    result = _estimate(food, weights)
    assert result["state"] == "not_enough_data"
    assert [m["gate"] for m in result["missing"]] == ["logged_days"]
    # Two daily summaries for one date are a conflict, not a logged day; diary
    # entries outrank a summary on the same date.
    days = me.day_calories([
        _food(0, 2000, source="summary"), _food(0, 2100, source="summary"),
        _food(1, 1900, source="summary"), _food(1, 2400),
    ], start=END - timedelta(days=27), end=END)
    assert days == {_day(0): None, _day(1): 2400}


def test_same_day_weigh_ins_use_the_latest_row():
    weights = me.canonical_weights([_weight(0, 80, row_id=5), _weight(0, 81, row_id=9),
                                    _weight(1, -1), _weight(2, float("nan"))],
                                   start=END - timedelta(days=27), end=END)
    assert weights == {_day(0): 81}


# --------------------------------------------------------------------------- #
# Noisy weights and gaps
# --------------------------------------------------------------------------- #

def test_trend_is_least_squares_not_first_minus_last():
    food, weights = _full_month(slope=0.0)
    weights[-1] = _weight(27, 81.4)  # one heavy last morning
    result = _estimate(food, weights)
    first_minus_last = (81.4 - 80) / 27 * 7
    assert result["trend_kg_per_week"] < first_minus_last / 3
    # The outlier widens the band through the standard error instead.
    assert result["trend_allowance_kcal"] > 0


def _noisy(seed, *, sd_kg=0.4, weigh_days=range(28), food_days=range(28)):
    rng = random.Random(seed)
    intake = {i: 2500 + rng.gauss(0, 250) for i in food_days}
    food = [_food(i, round(kcal)) for i, kcal in intake.items()]
    weights = [_weight(i, 80 - 0.05 * i + rng.gauss(0, sd_kg)) for i in weigh_days]
    truth = sum(round(k) for k in intake.values()) / len(intake) + 0.05 * 7700
    return food, weights, truth


def test_noisy_weights_band_holds_the_true_value_most_of_the_time():
    covered = 0
    widths = []
    for seed in range(200):
        food, weights, truth = _noisy(seed)
        result = _estimate(food, weights)
        assert result["state"] == "estimated"
        covered += result["low_kcal"] <= truth <= result["high_kcal"]
        widths.append(result["high_kcal"] - result["low_kcal"])
    # One standard error + 5 % of intake: with no logging bias in the synthetic
    # data the band should hold the true value well over two times in three.
    assert covered >= 150
    widths.sort()
    assert 300 <= widths[len(widths) // 2] <= 700


def test_gaps_in_weigh_ins_and_food_still_estimate_on_the_longest_window():
    # Food on the last 16 days only, weigh-ins every third day.
    food, weights, truth = _noisy(7, food_days=range(12, 28), weigh_days=range(0, 28, 3))
    result = _estimate(food, weights)
    assert result["state"] == "estimated"
    # 16 logged days are 80 % of at most 20 days: the window is 20 days long.
    assert result["window"] == {"start": _day(8), "end": END.isoformat(), "days": 20}
    assert result["logged_days"] == 16
    assert result["weigh_ins"] == len([d for d in range(0, 28, 3) if d >= 8])
    assert result["low_kcal"] < result["high_kcal"]


def test_sparse_weigh_ins_give_a_wider_band_than_daily_ones():
    daily = _estimate(*_noisy(3)[:2])
    sparse = _estimate(*_noisy(3, weigh_days=range(0, 28, 4))[:2])
    assert (sparse["high_kcal"] - sparse["low_kcal"]) > (daily["high_kcal"] - daily["low_kcal"])


def test_an_unbelievable_result_shows_no_number():
    # 600 kcal a day while gaining 0.3 kg a day is not a real maintenance.
    result = _estimate(*_full_month(intake=600, slope=0.3))
    assert result["state"] == "implausible"
    assert result["low_kcal"] is None and result["high_kcal"] is None


# --------------------------------------------------------------------------- #
# API: additive, and it never reaches targets or the suggestion
# --------------------------------------------------------------------------- #

def _seed(conn, end: date, *, days=28, intake=2400, slope=-0.04):
    for index in range(days):
        day = (end - timedelta(days=days - 1 - index)).isoformat()
        entry_id = conn.execute(
            "INSERT INTO nutrition_entries(date, meal, food_name, serving, calories, protein_g, "
            "carbs_g, fat_g, fiber_g, source) VALUES (?, 'lunch', 'Synthetic', '1', ?, 150, 0, 0, 0, 'user')",
            (day, intake)).lastrowid
        nutrition_knowledge.store(conn, "entry", entry_id, nutrition_knowledge.from_explicit_values(
            {"calories": intake, "protein_g": 150, "carbs_g": 0, "fat_g": 0, "fiber_g": 0,
             "sugar_g": 0, "saturated_fat_g": 0, "sodium_mg": 0}))
        conn.execute("INSERT INTO body_metrics(date, weight_kg, notes) VALUES (?, ?, '')",
                     (day, round(85 + slope * index, 3)))
    conn.commit()


@pytest.fixture
def private_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "s47.db")
    db.init_db()
    yield


def _review():
    response = client.get("/api/coaching/weekly-review",
                          params={"date": server_today().isoformat()}, headers=auth_headers())
    assert response.status_code == 200, response.text
    return response.json()


def test_api_empty_database_says_not_enough_data(private_db):
    estimate = _review()["maintenance_estimate"]
    assert estimate["state"] == "not_enough_data"
    assert [m["gate"] for m in estimate["missing"]] == ["days", "logged_days", "weigh_ins"]
    assert estimate["rule"]["min_days"] == 14 and estimate["rule"]["min_weigh_ins"] == 6


def test_api_estimates_from_stored_synthetic_month_and_is_additive(private_db):
    end = date.fromisoformat(wr.week_windows(server_today())["current_week"]["end"])
    with db.connect() as conn:
        _seed(conn, end)
    payload = _review()
    estimate = payload["maintenance_estimate"]
    # 2400 + 0.04 x 7700 = 2708; +/- 120 (no scatter) -> 2588-2828 -> 2550-2850.
    assert estimate["state"] == "estimated"
    assert (estimate["low_kcal"], estimate["high_kcal"]) == (2550, 2850)
    assert estimate["window"]["end"] == end.isoformat()
    # Every pre-S47 key is still there, untouched.
    assert {"schema_version", "state", "weeks", "cut_review", "safety", "prior_cycle",
            "current_proposal", "summary", "provenance", "recovery_observation"} <= payload.keys()
    assert payload["schema_version"] == wr.SCHEMA_VERSION


def test_api_estimate_never_changes_targets_or_the_suggestion(private_db, monkeypatch):
    end = date.fromisoformat(wr.week_windows(server_today())["current_week"]["end"])
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES ('goals', ?)",
                     ('{"calorie_target": 2000, "protein_target_g": 140}',))
        conn.commit()
        _seed(conn, end)
        goals_before = conn.execute("SELECT value FROM app_settings WHERE key='goals'").fetchone()[0]
    with_estimate = _review()
    assert with_estimate["maintenance_estimate"]["state"] == "estimated"
    monkeypatch.setattr(me, "estimate_maintenance",
                        lambda *a, **k: {"state": "not_enough_data", "missing": []})
    without = _review()
    assert without["cut_review"] == with_estimate["cut_review"]
    assert without["current_proposal"] == with_estimate["current_proposal"]
    with db.connect() as conn:
        assert conn.execute("SELECT value FROM app_settings WHERE key='goals'").fetchone()[0] == goals_before


def test_unavailable_review_has_no_estimate():
    response = client.get("/api/coaching/weekly-review", params={"date": "0001-01-05"},
                          headers=auth_headers())
    assert response.json()["state"] == "unavailable"
    assert "maintenance_estimate" not in response.json()


def test_a_lookback_before_the_first_representable_date_does_not_overflow():
    # 28 days before 0001-01-14 is not a date; the lookback is held at date.min.
    result = me.estimate_maintenance([], [], end="0001-01-14")
    assert result["state"] == "not_enough_data"
    assert me.days_before(date(1, 1, 14), 27) == date.min
