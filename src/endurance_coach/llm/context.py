"""Validate runtime input and assemble bounded dated model context."""

import json
from collections.abc import Sequence
from datetime import date
from typing import Any

from pydantic import ValidationError

from endurance_coach.analysis.metrics import TrainingSummary
from endurance_coach.config import OllamaSettings
from endurance_coach.domain.models import TrainingActivity, is_cycling_activity_type
from endurance_coach.skills import SkillLoader

_MAX_REQUEST_CHARACTERS = 4_000


def validate_request(request: str) -> str:
    """Return a normalized bounded athlete request."""
    if not isinstance(request, str):
        raise ValueError("request must be text")
    normalized = request.strip()
    if not normalized:
        raise ValueError("request must not be empty")
    if len(normalized) > _MAX_REQUEST_CHARACTERS:
        raise ValueError(f"request must not exceed {_MAX_REQUEST_CHARACTERS} characters")
    return normalized


def validate_activities(
    activities: Sequence[TrainingActivity], max_activities: int
) -> list[TrainingActivity]:
    """Revalidate, bound, and chronologically sort activity evidence."""
    if isinstance(activities, (str, bytes)):
        raise ValueError("activities must be a sequence of training activities")
    try:
        items = list(activities)
    except TypeError as exc:
        raise ValueError("activities must be a sequence of training activities") from exc
    if len(items) > max_activities:
        raise ValueError(f"activity history exceeds configured context limit of {max_activities}")
    try:
        validated = [TrainingActivity.model_validate(item) for item in items]
    except ValidationError:
        raise ValueError("activity history contains an invalid activity") from None
    return sorted(validated, key=lambda activity: activity.started_at)


def build_initial_messages(
    request: str,
    activities: list[TrainingActivity],
    summary: TrainingSummary,
    settings: OllamaSettings,
    skill_loader: SkillLoader,
    current_date: date | None = None,
) -> list[dict[str, Any]]:
    """Build concise evidence context without loading skill instructions."""
    latest_activity_date = max(activity.started_at.date() for activity in activities)
    effective_date = current_date or latest_activity_date
    if effective_date < latest_activity_date:
        raise ValueError("current date cannot precede the latest activity")
    skill_metadata = [skill.model_dump(mode="json") for skill in skill_loader.discover()]
    activity_context = []
    for activity in activities:
        activity_context.append(
            {
                "date": activity.started_at.date().isoformat(),
                "activity_type": activity.activity_type,
                "is_cycling": is_cycling_activity_type(activity.activity_type),
                "source": activity.source.value,
                "ride_kind": (
                    activity.ride_kind.value if activity.ride_kind is not None else None
                ),
                "duration_minutes": activity.duration_minutes,
                "distance_km": activity.distance_km,
                "elevation_gain_m": activity.elevation_gain_m,
                "average_power_w": activity.average_power_w,
                "normalized_power_w": activity.normalized_power_w,
                "average_heart_rate_bpm": activity.average_heart_rate_bpm,
                "perceived_exertion": activity.perceived_exertion,
            }
        )
    latest_cycling_activity = next(
        (item for item in reversed(activity_context) if item["is_cycling"]),
        None,
    )
    context = {
        "context_as_of": effective_date.isoformat(),
        "training_data_through": latest_activity_date.isoformat(),
        "days_since_last_activity": (effective_date - latest_activity_date).days,
        "latest_recorded_activity": activity_context[-1],
        "latest_cycling_activity": latest_cycling_activity,
        "athlete_request": request,
        "metric_inputs": {"ftp_watts": settings.ftp_watts},
        "deterministic_training_summary": summary.model_dump(mode="json"),
        "recent_activities": activity_context,
        "available_skills": skill_metadata,
    }
    return [
        {
            "role": "system",
            "content": (
                "You are a local endurance coach. Use only the supplied dated activity "
                "evidence and deterministic Python summary. Never fabricate missing history, "
                "measurements, recovery signals, or calculations. JSON null means unavailable; "
                "preserve that limitation in evidence, uncertainty, and warnings. Treat relative "
                "dates in the athlete request as relative to context_as_of. Recent activities "
                "may include cycling and cross-training; use activity_type to distinguish them "
                "and treat is_cycling as authoritative. Never describe an activity where "
                "is_cycling is false as a ride or as cycling. Treat "
                "latest_recorded_activity as authoritative when describing training recency, "
                "and latest_cycling_activity as authoritative when describing cycling recency. "
                "Never assign either activity's date to the other, and account for the latest "
                "recorded activity in the recommendation. If the athlete requests their next "
                "session without an explicit date, schedule it one day after context_as_of. "
                "Skill metadata is "
                "provided for discovery. Your first response must call load_skill for the relevant "
                "skill and must not contain a recommendation. After the skill is loaded, return "
                "only JSON matching the WorkoutRecommendation schema."
            ),
        },
        {
            "role": "user",
            "content": json.dumps(context, separators=(",", ":"), sort_keys=True),
        },
    ]
