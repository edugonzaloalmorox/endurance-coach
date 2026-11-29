"""Behavior tests for deterministic, non-clinical recovery trends."""

from datetime import date, timedelta

from endurance_coach.analysis import RecoveryTrendStatus, calculate_recovery_trends
from endurance_coach.domain import WellnessObservation


def test_recovery_trends_report_robust_changes_units_and_provenance() -> None:
    as_of = date(2026, 11, 29)
    observations = []
    for offset in range(28):
        recent = offset < 7
        observations.append(
            WellnessObservation(
                date=as_of - timedelta(days=offset),
                source="synthetic",
                sleep_seconds=72_000 if offset == 0 else (27_000 if recent else 25_200),
                hrv_ms=54 if recent else 50,
                resting_heart_rate_bpm=47 if recent else 50,
            )
        )

    report = calculate_recovery_trends(observations, as_of_date=as_of)
    sleep, hrv, heart_rate = report.signals

    assert sleep.status is RecoveryTrendStatus.AVAILABLE
    assert sleep.unit == "hours"
    assert sleep.baseline_median == 7.0
    assert sleep.recent_median == 7.5
    assert sleep.absolute_change == 0.5
    assert sleep.percent_change == 7.14
    assert sleep.baseline_sample_size == 21
    assert sleep.recent_sample_size == 7
    assert sleep.recent_outlier_count == 1
    assert sleep.sources[0].model_dump() == {
        "source": "synthetic",
        "observation_count": 28,
        "baseline_sample_size": 21,
        "recent_sample_size": 7,
    }
    assert "values were retained" in sleep.limitations[0]
    assert hrv.absolute_change == 4.0
    assert hrv.unit == "ms"
    assert heart_rate.absolute_change == -3.0
    assert heart_rate.unit == "bpm"


def test_recovery_trends_keep_missing_sparse_and_stale_signals_unknown() -> None:
    as_of = date(2026, 11, 29)
    observations = [
        WellnessObservation(
            date=as_of - timedelta(days=14),
            source="synthetic",
            sleep_seconds=25_200,
            hrv_ms=50,
        ),
        WellnessObservation(
            date=as_of - timedelta(days=1),
            source="synthetic",
            sleep_seconds=26_100,
        ),
    ]

    report = calculate_recovery_trends(observations, as_of_date=as_of)
    sleep, hrv, heart_rate = report.signals

    assert sleep.status is RecoveryTrendStatus.INSUFFICIENT_DATA
    assert sleep.baseline_sample_size == 1
    assert sleep.recent_sample_size == 1
    assert sleep.absolute_change is None
    assert hrv.status is RecoveryTrendStatus.STALE
    assert hrv.last_observation_date == as_of - timedelta(days=14)
    assert hrv.absolute_change is None
    assert heart_rate.status is RecoveryTrendStatus.UNAVAILABLE
    assert heart_rate.baseline_median is None
    assert heart_rate.recent_median is None
    assert heart_rate.sources == []


def test_recovery_trends_ignore_future_observations() -> None:
    as_of = date(2026, 11, 29)
    future = WellnessObservation(
        date=as_of + timedelta(days=1),
        source="synthetic",
        hrv_ms=100,
    )

    report = calculate_recovery_trends([future], as_of_date=as_of)

    assert report.signals[1].status is RecoveryTrendStatus.UNAVAILABLE
    assert report.signals[1].last_observation_date is None
