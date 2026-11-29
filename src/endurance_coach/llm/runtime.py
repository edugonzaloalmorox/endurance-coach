"""Bounded model runtime for evidence-based workout recommendations."""

import json
import re
from collections.abc import Sequence
from datetime import date
from typing import Any

from pydantic import ValidationError

from endurance_coach.analysis.metrics import summarize_training
from endurance_coach.analysis.recovery import RecoveryTrendReport, calculate_recovery_trends
from endurance_coach.config import ModelSettings
from endurance_coach.domain.models import (
    ToolDefinition,
    TrainingActivity,
    WorkoutRecommendation,
    is_cycling_activity_type,
)
from endurance_coach.llm.client import ChatClient, ChatRequest
from endurance_coach.llm.context import (
    build_initial_messages,
    validate_activities,
    validate_request,
)
from endurance_coach.llm.errors import (
    AgentClientError,
    AgentIterationLimitError,
    AgentProtocolError,
    AgentRuntimeError,
    AgentToolError,
)
from endurance_coach.llm.protocol import (
    execute_tool,
    parse_assistant_message,
    parse_tool_request,
    tool_definition,
)
from endurance_coach.skills import SkillLoader


def _activity_reference_terms(activity_type: str) -> tuple[str, ...]:
    """Return safe text fragments that identify an activity in model prose."""
    normalized = activity_type.strip().lower().replace("_", " ").replace("-", " ")
    if is_cycling_activity_type(activity_type):
        return ("cycling", "ride", "bike", "bicycl")
    aliases = {
        "run": ("run",),
        "running": ("run",),
        "hike": ("hik",),
        "hiking": ("hik",),
        "swim": ("swim",),
        "swimming": ("swim",),
        "walk": ("walk",),
        "walking": ("walk",),
        "strength": ("strength", "resistance", "gym"),
        "strength training": ("strength", "resistance", "gym"),
    }
    return aliases.get(normalized, (normalized,))


def _validate_latest_activity_consideration(
    recommendation: WorkoutRecommendation,
    latest_activity: TrainingActivity,
    step: int,
) -> None:
    """Require objective and rationale to acknowledge the latest training type."""
    terms = _activity_reference_terms(latest_activity.activity_type)
    missing_fields = [
        field_name
        for field_name in ("objective", "rationale")
        if not any(
            re.search(
                rf"\b{re.escape(term)}\w*\b",
                getattr(recommendation, field_name),
                flags=re.IGNORECASE,
            )
            for term in terms
        )
    ]
    if missing_fields:
        fields = " and ".join(missing_fields)
        raise AgentProtocolError(
            f"model {fields} did not account for latest activity type "
            f"{latest_activity.activity_type!r} at step {step}"
        )


def _validate_combined_evidence(
    recommendation: WorkoutRecommendation,
    step: int,
) -> None:
    """Require the recommendation to cite both supplied evidence domains."""
    sources = {item.source.strip().casefold() for item in recommendation.evidence}
    training_sources = {
        "deterministic_training_summary",
        "recent_activities",
        "latest_recorded_activity",
        "latest_cycling_activity",
    }
    missing = []
    if sources.isdisjoint(training_sources):
        missing.append("training")
    if "deterministic_recovery_trends" not in sources:
        missing.append("recovery")
    if missing:
        raise AgentProtocolError(
            "model recommendation did not cite "
            f"{' and '.join(missing)} evidence at step {step}"
        )


def _recommendation_schema() -> dict[str, Any]:
    """Return a portable recommendation schema with local references expanded."""
    schema = WorkoutRecommendation.model_json_schema()
    definitions = schema.get("$defs", {})

    def expand(node: Any) -> Any:
        if isinstance(node, list):
            return [expand(item) for item in node]
        if not isinstance(node, dict):
            return node
        reference = node.get("$ref")
        if isinstance(reference, str) and reference.startswith("#/$defs/"):
            name = reference.removeprefix("#/$defs/")
            target = definitions.get(name)
            if isinstance(target, dict):
                expanded = expand(target)
                return {
                    **expanded,
                    **{
                        key: expand(value)
                        for key, value in node.items()
                        if key != "$ref"
                    },
                }
        return {
            key: expand(value)
            for key, value in node.items()
            if key != "$defs"
        }

    return expand(schema)


class AgentRuntime:
    """Coordinate provider-agnostic messages, skill loading, and validation."""

    def __init__(
        self,
        settings: ModelSettings,
        skill_loader: SkillLoader,
        client: ChatClient,
    ) -> None:
        self.settings = settings
        self.skill_loader = skill_loader
        self.client = client

    @staticmethod
    def validate_output(payload: dict[str, Any]) -> WorkoutRecommendation:
        """Validate untrusted model output at the application boundary."""
        return WorkoutRecommendation.model_validate(payload)

    def run(
        self,
        request: str,
        activities: Sequence[TrainingActivity],
        *,
        recovery_trends: RecoveryTrendReport | None = None,
        current_date: date | None = None,
    ) -> WorkoutRecommendation:
        """Return one validated recommendation using bounded local-model tool calls.

        Activity validation and all training calculations happen before the model is
        called. Full skill instructions enter message history only after the model
        explicitly requests the supported ``load_skill`` tool.

        Args:
            request: Athlete's non-empty workout question.
            activities: Recent, validated activities used as training evidence.
            recovery_trends: Deterministic recovery comparisons. When omitted, the
                runtime supplies explicit unavailable recovery signals.
            current_date: Date used to resolve relative requests. Defaults to the
                latest supplied activity date for deterministic callers.

        Returns:
            A recommendation validated against the public workout contract.

        Raises:
            ValueError: If request or activity inputs are invalid or out of bounds.
            MissingTrainingDataError: If no activity history is supplied.
            AgentRuntimeError: If the client, tool loop, or model response fails.
        """
        normalized_request = validate_request(request)
        validated_activities = validate_activities(
            activities, self.settings.max_context_activities
        )
        cycling_activities = [
            activity
            for activity in validated_activities
            if is_cycling_activity_type(activity.activity_type)
        ]
        summary = summarize_training(cycling_activities, self.settings.ftp_watts)
        latest_activity_date = validated_activities[-1].started_at.date()
        effective_date = current_date or latest_activity_date
        if recovery_trends is None:
            validated_recovery_trends = calculate_recovery_trends(
                [], as_of_date=effective_date
            )
        else:
            validated_recovery_trends = RecoveryTrendReport.model_validate(recovery_trends)
            if validated_recovery_trends.as_of_date != effective_date:
                raise ValueError("recovery trends must use the runtime current date")
        messages = build_initial_messages(
            normalized_request,
            validated_activities,
            summary,
            self.settings,
            self.skill_loader,
            validated_recovery_trends,
            current_date,
        )
        tools = [tool_definition()]
        loaded_skills: set[str] = set()

        for step in range(1, self.settings.max_steps + 1):
            response_message = self._chat(
                messages,
                tools,
                step,
                require_recommendation=bool(loaded_skills),
            )
            assistant_message, tool_calls, content = parse_assistant_message(
                response_message, step
            )
            messages.append(assistant_message)

            if tool_calls:
                for call_number, raw_call in enumerate(tool_calls, start=1):
                    request_model = parse_tool_request(raw_call, step, call_number)
                    result = execute_tool(self.skill_loader, request_model, step)
                    if isinstance(result.content, dict):
                        loaded_skills.add(str(result.content["name"]))
                    messages.append(
                        {
                            "role": "tool",
                            "tool_name": result.name,
                            "content": result.model_dump_json(),
                        }
                    )
                continue

            if content is None or not content.strip():
                raise AgentProtocolError(f"model returned an empty response at step {step}")
            if not loaded_skills:
                if step == self.settings.max_steps:
                    raise AgentProtocolError(
                        f"model returned a recommendation before loading a skill at step {step}"
                    )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Do not return a recommendation yet. Call load_skill for the "
                            "relevant available skill now, with no other content."
                        ),
                    }
                )
                continue
            try:
                recommendation = self._parse_final_output(content, step)
                _validate_latest_activity_consideration(
                    recommendation,
                    validated_activities[-1],
                    step,
                )
                _validate_combined_evidence(recommendation, step)
            except AgentProtocolError as exc:
                if step == self.settings.max_steps:
                    raise
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "The previous response did not match the required "
                            "WorkoutRecommendation JSON schema. Correct it using only the "
                            "existing evidence and loaded skill. Both objective and rationale "
                            "must explicitly account for latest_recorded_activity, including "
                            "its activity_type. Evidence must cite both the deterministic "
                            "training data and deterministic recovery trends, including an "
                            "explicit unavailable recovery result when applicable. Then return "
                            "JSON only. "
                            f"Validation details: {exc}"
                        ),
                    }
                )
                continue
            if recommendation.source_skill not in loaded_skills:
                raise AgentProtocolError(
                    f"model referenced an unloaded source skill at step {step}"
                )
            return recommendation

        raise AgentIterationLimitError(
            f"model did not return a final response within {self.settings.max_steps} steps"
        )

    def _chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition],
        step: int,
        *,
        require_recommendation: bool,
    ) -> Any:
        try:
            return self.client.complete(
                ChatRequest(
                    model=self.settings.model,
                    messages=messages,
                    temperature=self.settings.temperature,
                    context_length=self.settings.context_length,
                    max_output_tokens=self.settings.max_output_tokens,
                    tools=None if require_recommendation else tools,
                    response_schema=(
                        _recommendation_schema() if require_recommendation else None
                    ),
                )
            )
        except Exception as exc:
            raise AgentClientError(
                f"model provider request failed at step {step} ({type(exc).__name__})"
            ) from None

    def _parse_final_output(self, content: str, step: int) -> WorkoutRecommendation:
        try:
            payload = json.loads(content)
        except json.JSONDecodeError:
            raise AgentProtocolError(
                f"model returned invalid JSON at step {step}"
            ) from None
        if not isinstance(payload, dict):
            raise AgentProtocolError(
                f"model returned a non-object recommendation at step {step}"
            )
        try:
            return self.validate_output(payload)
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                for error in exc.errors(include_input=False)[:8]
            )
            raise AgentProtocolError(
                f"model returned an invalid workout recommendation at step {step}: {details}"
            ) from None


__all__ = [
    "AgentClientError",
    "AgentIterationLimitError",
    "AgentProtocolError",
    "AgentRuntime",
    "AgentRuntimeError",
    "AgentToolError",
]
