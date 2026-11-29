"""Deterministic trends for measured recovery observations."""

from collections.abc import Iterable
from datetime import date, timedelta
from enum import StrEnum
from statistics import median

from pydantic import BaseModel, ConfigDict, Field, model_validator

from endurance_coach.domain import WellnessObservation


class RecoveryTrendStatus(StrEnum):
    """Whether a recovery signal supports a current comparison."""

    AVAILABLE = "available"
    INSUFFICIENT_DATA = "insufficient_data"
    STALE = "stale"
    UNAVAILABLE = "unavailable"


class RecoverySourceCount(BaseModel):
    """Measurement counts from one recovery-data source."""

    model_config = ConfigDict(extra="forbid")

    source: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    observation_count: int = Field(gt=0)
    baseline_sample_size: int = Field(ge=0)
    recent_sample_size: int = Field(ge=0)


class RecoverySignalTrend(BaseModel):
    """One non-clinical baseline-versus-recent signal comparison."""

    model_config = ConfigDict(extra="forbid")

    signal: str
    unit: str
    status: RecoveryTrendStatus
    baseline_start_date: date
    baseline_end_date: date
    recent_start_date: date
    recent_end_date: date
    baseline_median: float | None
    recent_median: float | None
    absolute_change: float | None
    percent_change: float | None
    baseline_sample_size: int = Field(ge=0)
    recent_sample_size: int = Field(ge=0)
    baseline_outlier_count: int = Field(ge=0)
    recent_outlier_count: int = Field(ge=0)
    last_observation_date: date | None
    sources: list[RecoverySourceCount]
    limitations: list[str]

    @model_validator(mode="after")
    def comparison_matches_status(self) -> "RecoverySignalTrend":
        """Keep unavailable comparisons explicitly null."""
        if self.status is not RecoveryTrendStatus.AVAILABLE and any(
            value is not None for value in (self.absolute_change, self.percent_change)
        ):
            raise ValueError("unavailable recovery comparisons cannot report a change")
        if self.status is RecoveryTrendStatus.AVAILABLE and self.absolute_change is None:
            raise ValueError("available recovery comparisons require an absolute change")
        return self


class RecoveryTrendReport(BaseModel):
    """Recovery signal trends for explicit recent and baseline windows."""

    model_config = ConfigDict(extra="forbid")

    as_of_date: date
    recent_days: int = Field(gt=0)
    baseline_days: int = Field(gt=0)
    minimum_samples_per_window: int = Field(gt=0)
    maximum_staleness_days: int = Field(ge=0)
    signals: list[RecoverySignalTrend]


_SIGNALS = (
    ("sleep", "hours", "sleep_seconds", 1 / 3600),
    ("hrv", "ms", "hrv_ms", 1.0),
    ("resting_heart_rate", "bpm", "resting_heart_rate_bpm", 1.0),
)


def _rounded_median(values: list[float]) -> float | None:
    return None if not values else round(float(median(values)), 2)


def _outlier_count(values: list[float]) -> int:
    """Count robust median-deviation outliers without excluding them."""
    if len(values) < 4:
        return 0
    center = float(median(values))
    deviations = [abs(value - center) for value in values]
    median_deviation = float(median(deviations))
    if median_deviation == 0:
        return sum(value != center for value in values)
    return sum(0.6745 * abs(value - center) / median_deviation > 3.5 for value in values)


def calculate_recovery_trends(
    observations: Iterable[WellnessObservation],
    *,
    as_of_date: date,
    recent_days: int = 7,
    baseline_days: int = 21,
    minimum_samples_per_window: int = 3,
    maximum_staleness_days: int = 3,
) -> RecoveryTrendReport:
    """Compare recent recovery measurements with a preceding robust baseline.

    Medians limit the influence of unusual measurements. Outliers are reported but
    retained, and no direction is interpreted as favorable or unfavorable.

    Args:
        observations: Measured daily wellness observations with source provenance.
        as_of_date: Inclusive end date for the recent window.
        recent_days: Number of calendar days in the recent window.
        baseline_days: Number of preceding calendar days in the baseline window.
        minimum_samples_per_window: Samples required in each window for a comparison.
        maximum_staleness_days: Maximum age of the latest measurement for a current trend.

    Returns:
        A trend for each supported signal, including explicit unavailable states.

    Raises:
        ValueError: If window or sample configuration is invalid.
    """
    if recent_days <= 0 or baseline_days <= 0 or minimum_samples_per_window <= 0:
        raise ValueError("recovery window and sample sizes must be positive")
    if maximum_staleness_days < 0:
        raise ValueError("maximum_staleness_days cannot be negative")

    items = [item for item in observations if item.date <= as_of_date]
    recent_start = as_of_date - timedelta(days=recent_days - 1)
    baseline_end = recent_start - timedelta(days=1)
    baseline_start = baseline_end - timedelta(days=baseline_days - 1)
    trends: list[RecoverySignalTrend] = []

    for signal, unit, field_name, scale in _SIGNALS:
        measured = [
            (item, float(value) * scale)
            for item in items
            if (value := getattr(item, field_name)) is not None
        ]
        baseline = [
            value for item, value in measured if baseline_start <= item.date <= baseline_end
        ]
        recent = [value for item, value in measured if recent_start <= item.date <= as_of_date]
        last_date = max((item.date for item, _ in measured), default=None)
        sources = []
        for source in sorted({item.source for item, _ in measured}):
            source_items = [(item, value) for item, value in measured if item.source == source]
            sources.append(
                RecoverySourceCount(
                    source=source,
                    observation_count=len(source_items),
                    baseline_sample_size=sum(
                        baseline_start <= item.date <= baseline_end for item, _ in source_items
                    ),
                    recent_sample_size=sum(
                        recent_start <= item.date <= as_of_date for item, _ in source_items
                    ),
                )
            )

        limitations: list[str] = []
        if not measured:
            status = RecoveryTrendStatus.UNAVAILABLE
            limitations.append(f"No measured {signal} observations are available.")
        elif last_date is not None and (as_of_date - last_date).days > maximum_staleness_days:
            status = RecoveryTrendStatus.STALE
            limitations.append(
                f"Latest {signal} observation is {(as_of_date - last_date).days} days old; "
                f"maximum age is {maximum_staleness_days} days."
            )
        elif len(baseline) < minimum_samples_per_window or len(recent) < minimum_samples_per_window:
            status = RecoveryTrendStatus.INSUFFICIENT_DATA
            limitations.append(
                f"At least {minimum_samples_per_window} samples are required in each window."
            )
        else:
            status = RecoveryTrendStatus.AVAILABLE

        baseline_outliers = _outlier_count(baseline)
        recent_outliers = _outlier_count(recent)
        if baseline_outliers or recent_outliers:
            limitations.append(
                "Robust outlier screening found "
                f"{baseline_outliers} baseline and {recent_outliers} recent unusual "
                "measurement(s); values were retained and medians were used."
            )
        baseline_value = _rounded_median(baseline)
        recent_value = _rounded_median(recent)
        absolute_change = None
        percent_change = None
        if status is RecoveryTrendStatus.AVAILABLE:
            assert baseline_value is not None and recent_value is not None
            absolute_change = round(recent_value - baseline_value, 2)
            if baseline_value != 0:
                percent_change = round(absolute_change / baseline_value * 100, 2)

        trends.append(
            RecoverySignalTrend(
                signal=signal,
                unit=unit,
                status=status,
                baseline_start_date=baseline_start,
                baseline_end_date=baseline_end,
                recent_start_date=recent_start,
                recent_end_date=as_of_date,
                baseline_median=baseline_value,
                recent_median=recent_value,
                absolute_change=absolute_change,
                percent_change=percent_change,
                baseline_sample_size=len(baseline),
                recent_sample_size=len(recent),
                baseline_outlier_count=baseline_outliers,
                recent_outlier_count=recent_outliers,
                last_observation_date=last_date,
                sources=sources,
                limitations=limitations,
            )
        )

    return RecoveryTrendReport(
        as_of_date=as_of_date,
        recent_days=recent_days,
        baseline_days=baseline_days,
        minimum_samples_per_window=minimum_samples_per_window,
        maximum_staleness_days=maximum_staleness_days,
        signals=trends,
    )
