"""S53 item 1: the Weekly Review weight change is week average vs week average.

Default rule from the S53 brief (the owner has not yet confirmed it): when the
reviewed week and the comparison week each have at least two weigh-in days,
``change_kg_per_week`` = mean(reviewed week) − mean(comparison week) and
``change_pct_per_week`` = that ÷ mean(comparison week) × 100. Otherwise the old
first-to-last rule applies unchanged. Decimal arithmetic, no rounding before band
selection, the same "2 weight days + 4 food days" gate, and no key added to or
removed from ``cut_review``. Every database here is a fresh synthetic file.
"""
from datetime import date, timedelta
from pathlib import Path

import pytest

from app import weekly_review as wr
from test_api_weekly_suggestion import AS_OF, REVIEW, WEEK_START, _eat, _review, _weigh, fresh_db  # noqa: F401

CLEAR = {"state": "clear"}


def _week(weights, *, food_days=6, start="2026-10-19"):
    """A reviewed-week summary whose first/last weigh-ins match ``weights``."""
    first = date.fromisoformat(start)
    if len(weights) < 1:
        return {"body_weight": {"observations": 0, "earliest": None, "latest": None},
                "nutrition": {"known_days": food_days}}
    return {"body_weight": {"observations": len(weights),
                            "earliest": {"date": first.isoformat(), "weight_kg": weights[0]},
                            "latest": {"date": (first + timedelta(days=6)).isoformat(),
                                       "weight_kg": weights[-1]}},
            "nutrition": {"known_days": food_days}}


def fallback_verdict(current):
    return wr.summarize_cut_review(_week(current), safety=CLEAR, weight_direction="lose")["verdict"]


def _cut(current, comparison, **kwargs):
    return wr.summarize_cut_review(
        _week(current, food_days=kwargs.pop("food_days", 6)), safety=CLEAR,
        week_weigh_ins={"current_week": current, "comparison_week": comparison}, **kwargs)


def test_week_averages_win_over_a_noisy_first_and_last():
    # First 80.2 -> last 80.6 says +0.47 kg/week; the averages fell 80.67 -> 80.45.
    current, comparison = [80.2, 80.6, 80.4, 80.6], [80.9, 80.6, 80.5]
    fallback = wr.summarize_cut_review(_week(current), safety=CLEAR)
    assert fallback["change_kg_per_week"] == pytest.approx((80.6 - 80.2) * 7 / 6)
    assert fallback["change_kg_per_week"] > 0

    result = _cut(current, comparison, weight_direction="lose")
    expected = 80.45 - (80.9 + 80.6 + 80.5) / 3
    assert result["change_kg_per_week"] == pytest.approx(expected)
    assert result["change_kg_per_week"] < 0
    assert result["change_pct_per_week"] == pytest.approx(expected / ((80.9 + 80.6 + 80.5) / 3) * 100)
    assert result["change_pct_per_week"] < 0
    # The verdict and band position read the new number: -0.27 %/wk sits inside
    # the lose band, where first-to-last (+0.58 %/wk) would have said "Not losing".
    assert result["verdict"] == "On pace"
    assert fallback_verdict(current) == "Not losing"
    assert result["band_position"] == wr.band_position(result["change_pct_per_week"],
                                                       wr.GOAL_REVIEW_BANDS["lose"])
    # No key added or removed.
    assert set(result) == set(fallback)


def test_one_weigh_in_day_in_the_comparison_week_keeps_first_to_last():
    current = [80.2, 80.6, 80.4, 80.6]
    result = _cut(current, [80.9])
    assert result["change_kg_per_week"] == pytest.approx((80.6 - 80.2) * 7 / 6)
    assert result["change_pct_per_week"] == pytest.approx((80.6 - 80.2) * 7 / 6 / 80.2 * 100)
    # And with no comparison data at all.
    assert _cut(current, [])["change_kg_per_week"] == pytest.approx((80.6 - 80.2) * 7 / 6)
    assert wr.summarize_cut_review(_week(current), safety=CLEAR, week_weigh_ins=None)[
        "change_kg_per_week"] == pytest.approx((80.6 - 80.2) * 7 / 6)


@pytest.mark.parametrize("current,comparison,food_days,missing", [
    ([80.0], [80.5, 80.4], 6, ["Log weight 2+ times next week"]),
    ([80.0, 79.9], [80.5, 80.4], 3, ["Log food on 4+ days"]),
    ([80.0], [80.5, 80.4], 3, ["Log weight 2+ times next week", "Log food on 4+ days"]),
])
def test_the_gate_still_decides_missing(current, comparison, food_days, missing):
    result = _cut(current, comparison, food_days=food_days, weight_direction="lose")
    assert result["missing"] == missing
    assert result["verdict"] is None
    if len(current) < 2:
        # One reviewed weigh-in: no pace at all, whatever the week before holds.
        assert result["change_kg_per_week"] is None and result["change_pct_per_week"] is None
    else:
        assert result["change_kg_per_week"] == pytest.approx(79.95 - 80.45)


@pytest.mark.parametrize("current,verdict", [
    # Comparison mean 80.0 exactly. -0.2 kg = -0.25 %/wk is the lose band's edge.
    ([79.9, 79.7], "On pace"),
    ([79.9, 79.700002], "Slow"),
    # -0.8 kg = -1.0 %/wk, the other edge.
    ([79.3, 79.1], "On pace"),
    ([79.3, 79.099998], "Fast, watch strength"),
])
def test_band_boundaries_stay_exact(current, verdict):
    result = _cut(current, [80.1, 79.9], weight_direction="lose")
    assert result["verdict"] == verdict, result["change_pct_per_week"]


def test_the_owners_own_kg_rate_reads_the_averaged_change():
    # Own target -0.5 kg/week; averaged change -0.5 exactly sits on target.
    result = _cut([79.6, 79.4], [80.1, 79.9], weight_direction="lose", target_rate_kg_per_week=-0.5)
    assert result["change_kg_per_week"] == pytest.approx(-0.5)
    assert result["verdict"] is not None
    assert result["target_rate_kg_per_week"] == -0.5


def test_weigh_in_days_use_canonical_precedence():
    window = {"start": "2026-10-19", "end": "2026-10-25"}
    rows = [
        {"id": 1, "date": "2026-10-19", "weight_kg": 81.0},
        {"id": 3, "date": "2026-10-19", "weight_kg": 80.0},  # highest id wins the date
        {"id": 2, "date": "2026-10-19", "weight_kg": 82.0},
        {"id": 4, "date": "2026-10-20", "weight_kg": 0},       # not positive
        {"id": 5, "date": "2026-10-21", "weight_kg": float("nan")},
        {"id": 6, "date": "2026-10-22", "weight_kg": 79.5},
        {"id": 7, "date": "2026-10-26", "weight_kg": 70.0},    # outside the window
    ]
    assert wr.weigh_in_days(rows, window=window) == [80.0, 79.5]


def test_api_returns_the_week_average_change(fresh_db):  # noqa: F811
    # Comparison week: 81.0, 80.8, 80.7 (mean 80.833…). Reviewed week: a light
    # first morning and a heavy last one (first->last +0.3) around a lower mean.
    previous = WEEK_START - timedelta(days=7)
    for offset, weight in ((0, 81.0), (3, 80.8), (6, 80.7)):
        _weigh(previous + timedelta(days=offset), weight)
    for offset, weight in ((0, 80.2), (2, 80.4), (4, 80.3), (6, 80.5)):
        _weigh(WEEK_START + timedelta(days=offset), weight)
    for offset in range(5):
        _eat(WEEK_START + timedelta(days=offset))
    cut = _review(AS_OF)["cut_review"]
    expected = (80.2 + 80.4 + 80.3 + 80.5) / 4 - (81.0 + 80.8 + 80.7) / 3
    assert cut["change_kg_per_week"] == pytest.approx(expected)
    assert cut["change_kg_per_week"] < 0
    assert cut["change_pct_per_week"] < 0


def test_api_falls_back_when_the_week_before_has_one_weigh_in(fresh_db):  # noqa: F811
    _weigh(WEEK_START - timedelta(days=4), 81.0)
    for offset, weight in ((0, 80.2), (2, 80.4), (4, 80.3), (6, 80.5)):
        _weigh(WEEK_START + timedelta(days=offset), weight)
    for offset in range(5):
        _eat(WEEK_START + timedelta(days=offset))
    cut = _review(AS_OF)["cut_review"]
    assert cut["change_kg_per_week"] == pytest.approx((80.5 - 80.2) * 7 / 6)


def test_the_card_names_the_rule_it_used():
    app = (Path(__file__).resolve().parents[1] / "app" / "static" / "app.js").read_text()
    assert "function cutReviewWeekAveraged(week, previous)" in app
    assert "Change is this week\\'s average weigh-in minus the week before\\'s average" in app
    assert "Fallback used this week, because one of the two weeks has fewer than 2 weigh-in days" in app
