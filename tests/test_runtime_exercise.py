"""Agent runtime context, skill-loop, and bounded-failure behavior."""

import copy
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from endurance_coach.analysis import MissingTrainingDataError, calculate_recovery_trends
from endurance_coach.config import OllamaSettings
from endurance_coach.domain import WellnessObservation
from endurance_coach.llm import (
    AgentClientError,
    AgentIterationLimitError,
    AgentProtocolError,
    AgentRuntime,
    AgentToolError,
)
from endurance_coach.skills import SkillLoader


class ScriptedModelClient:
    """Emit prescribed provider-neutral responses and record request snapshots."""

    def __init__(self, *responses) -> None:
        self.responses = list(responses)
        self.requests = []

    def complete(self, request):
        self.requests.append(copy.deepcopy(request))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response["message"]


def tool_call(name="load_skill", arguments=None, *, thinking=None):
    message = {
        "role": "assistant",
        "tool_calls": [
            {
                "function": {
                    "name": name,
                    "arguments": {"name": "plan-workout"} if arguments is None else arguments,
                }
            }
        ],
    }
    if thinking is not None:
        message["thinking"] = thinking
    return {"message": message}


def final_response(activity_type="cycling"):
    if activity_type == "run":
        objective = (
            "Support recovery from the latest run while maintaining cycling consistency."
        )
        rationale = (
            "The latest recorded session was a run, so its cross-training load supports "
            "an easy ride next."
        )
    else:
        objective = "Support cycling recovery while maintaining easy aerobic movement."
        rationale = "Recent cycling volume was high and the latest session was a recovery ride."
    payload = {
        "workout_date": "2026-11-04",
        "title": "Easy spin",
        "ride_kind": "recovery",
        "duration_minutes": 30,
        "objective": objective,
        "rationale": rationale,
        "evidence": [
            {
                "observation": "Ten rides totalled 423.1 km in the training window.",
                "source": "deterministic_training_summary",
            },
            {
                "observation": "Recovery signals are unavailable in the supplied window.",
                "source": "deterministic_recovery_trends",
            },
        ],
        "uncertainty": {
            "level": "medium",
            "reasons": ["Two activities have no power measurement."],
        },
        "steps": [
            {"name": "Easy spin", "duration_minutes": 30, "intensity": "RPE 2"}
        ],
        "warnings": ["Use RPE because some recent power data is unavailable."],
        "source_skill": "plan-workout",
    }
    return {"message": {"role": "assistant", "content": json.dumps(payload)}}


def make_runtime(client=None, **settings) -> AgentRuntime:
    return AgentRuntime(
        settings=OllamaSettings(**settings),
        skill_loader=SkillLoader(Path("coach_skills")),
        client=client,
    )


def test_runtime_executes_skill_tool_call_and_validates_final_output(activities):
    client = ScriptedModelClient(
        tool_call(thinking="private chain of thought"),
        final_response(),
    )

    result = make_runtime(client).run("What should I ride tomorrow?", activities)

    assert len(client.requests) == 2
    assert result.source_skill == "plan-workout"
    assert result.duration_minutes == 30
    assert client.requests[0].model == "qwen3:8b"
    assert client.requests[0].response_schema is None
    assert client.requests[0].tools is not None
    assert client.requests[1].tools is None
    recommendation_schema = client.requests[1].response_schema
    assert recommendation_schema is not None
    assert recommendation_schema["type"] == "object"
    assert set(recommendation_schema["required"]) == {
        "workout_date",
        "title",
        "ride_kind",
        "duration_minutes",
        "objective",
        "rationale",
        "evidence",
        "uncertainty",
        "steps",
        "source_skill",
    }
    assert "$defs" not in recommendation_schema

    first_messages = client.requests[0].messages
    assert [message["role"] for message in first_messages] == ["system", "user"]
    assert "# Plan a cycling workout" not in json.dumps(first_messages)
    assert "Never fabricate missing history" in first_messages[0]["content"]

    context = json.loads(first_messages[1]["content"])
    assert all("instructions" not in skill for skill in context["available_skills"])
    assert context["context_as_of"] == "2026-11-03"
    assert context["training_data_through"] == "2026-11-03"
    assert context["days_since_last_activity"] == 0
    assert context["available_skills"] == [
        {
            "name": "analyze-training",
            "description": (
                "Analyzes recent cycling, cross-training, and measured recovery from supplied "
                "deterministic evidence. Use when a cyclist asks about training patterns, load, "
                "consistency, progress, recovery, or what the evidence suggests."
            ),
        },
        {
            "name": "plan-workout",
            "description": (
                "Plans one safe cycling workout from recent training, cross-training, and "
                "measured recovery trends. Use when a cyclist asks what ride to do next or "
                "requests a workout recommendation."
            ),
        }
    ]
    assert context["metric_inputs"] == {"ftp_watts": 250}
    assert context["deterministic_training_summary"]["total_tss"] == 735.5
    assert context["deterministic_training_summary"]["activities_missing_power"] == 2
    recovery = context["deterministic_recovery_trends"]
    assert recovery["as_of_date"] == "2026-11-03"
    assert {signal["status"] for signal in recovery["signals"]} == {"unavailable"}
    missing_power = context["recent_activities"][1]
    assert missing_power["average_power_w"] is None
    assert missing_power["normalized_power_w"] is None

    second_messages = client.requests[1].messages
    assert [message["role"] for message in second_messages] == [
        "system",
        "user",
        "assistant",
        "tool",
    ]
    assert "private chain of thought" not in json.dumps(second_messages)
    tool_result = json.loads(second_messages[-1]["content"])
    assert tool_result["tool_call_id"] == "step-1-call-1"
    assert tool_result["name"] == "load_skill"
    assert tool_result["is_error"] is False
    assert tool_result["content"]["name"] == "plan-workout"
    assert "# Plan a cycling workout" in tool_result["content"]["instructions"]

    tool = client.requests[0].tools[0]
    assert tool.name == "load_skill"
    assert tool.input_schema["required"] == ["name"]
    assert tool.input_schema["additionalProperties"] is False


def test_runtime_supplies_available_recovery_trends_with_training(activities):
    as_of = date(2026, 11, 3)
    observations = [
        WellnessObservation(
            date=as_of - timedelta(days=27 - offset),
            source="coros",
            hrv_ms=55 if offset < 21 else 45,
        )
        for offset in range(28)
    ]
    recovery = calculate_recovery_trends(observations, as_of_date=as_of)
    client = ScriptedModelClient(tool_call(), final_response())

    make_runtime(client).run(
        "What should I ride tomorrow?",
        activities,
        recovery_trends=recovery,
        current_date=as_of,
    )

    context = json.loads(client.requests[0].messages[1]["content"])
    hrv = next(
        signal
        for signal in context["deterministic_recovery_trends"]["signals"]
        if signal["signal"] == "hrv"
    )
    assert hrv["status"] == "available"
    assert hrv["baseline_median"] == 55.0
    assert hrv["recent_median"] == 45.0
    assert hrv["sources"][0]["source"] == "coros"


@pytest.mark.parametrize(
    ("kept_evidence_index", "missing_domain"),
    [(0, "recovery"), (1, "training")],
)
def test_runtime_rejects_recommendation_that_ignores_evidence_domain(
    activities, kept_evidence_index, missing_domain
):
    response = final_response()
    payload = json.loads(response["message"]["content"])
    payload["evidence"] = [payload["evidence"][kept_evidence_index]]
    response["message"]["content"] = json.dumps(payload)
    client = ScriptedModelClient(tool_call(), response)

    with pytest.raises(
        AgentProtocolError, match=f"did not cite {missing_domain} evidence"
    ):
        make_runtime(client, max_steps=2).run("Plan tomorrow", activities)


def test_runtime_distinguishes_latest_cross_training_from_latest_ride(activities):
    latest_run = activities[-1].model_copy(
        update={
            "activity_id": "run-010",
            "activity_type": "run",
            "source_activity_id": "run-010",
            "title": "Synthetic cross-training",
            "ride_kind": None,
            "average_power_w": 275,
            "normalized_power_w": 300,
        }
    )
    supplied = [*activities[:-1], latest_run]
    client = ScriptedModelClient(tool_call(), final_response(), final_response("run"))

    make_runtime(client).run("Recommend my next cycling session", supplied)

    messages = client.requests[0].messages
    context = json.loads(messages[1]["content"])
    assert context["training_data_through"] == "2026-11-03"
    assert context["days_since_last_activity"] == 0
    assert context["deterministic_training_summary"]["end_date"] == "2026-11-01"
    assert context["deterministic_training_summary"]["activity_count"] == 9
    assert context["latest_recorded_activity"] == {
        "activity_type": "run",
        "average_heart_rate_bpm": 116,
        "average_power_w": 275,
        "date": "2026-11-03",
        "distance_km": 18.7,
        "duration_minutes": 45,
        "elevation_gain_m": 100,
        "is_cycling": False,
        "normalized_power_w": 300,
        "perceived_exertion": 2,
        "ride_kind": None,
        "source": "synthetic",
    }
    assert context["latest_cycling_activity"]["date"] == "2026-11-01"
    assert context["latest_cycling_activity"]["activity_type"] == "cycling"
    assert context["latest_cycling_activity"]["is_cycling"] is True
    assert context["deterministic_training_summary"]["total_tss"] == 735.5
    assert all("title" not in item for item in context["recent_activities"])
    assert "schedule it one day after context_as_of" in messages[0]["content"]
    assert "Cycling is the athlete's primary long-term sport" in messages[0]["content"]
    correction = client.requests[2].messages[-1]
    assert correction["role"] == "user"
    assert "latest activity type 'run'" in correction["content"]


def test_runtime_refuses_to_plan_without_activity_data():
    client = ScriptedModelClient(final_response())

    with pytest.raises(MissingTrainingDataError, match="activity"):
        make_runtime(client).run("What should I ride tomorrow?", [])

    assert client.requests == []


@pytest.mark.parametrize("request_value", ["", "   ", 123])
def test_runtime_rejects_invalid_request_before_calling_model(activities, request_value):
    client = ScriptedModelClient(final_response())

    with pytest.raises(ValueError, match="request"):
        make_runtime(client).run(request_value, activities)

    assert client.requests == []


def test_runtime_revalidates_activity_inputs_before_calling_model(activities):
    invalid = activities[0].model_dump()
    invalid["duration_minutes"] = 0
    client = ScriptedModelClient(final_response())

    with pytest.raises(ValueError, match="invalid activity"):
        make_runtime(client).run("Plan tomorrow", [invalid])

    assert client.requests == []


def test_runtime_bounds_activity_context(activities):
    client = ScriptedModelClient(final_response())

    with pytest.raises(ValueError, match="context limit of 2"):
        make_runtime(client, max_context_activities=2).run("Plan tomorrow", activities)

    assert client.requests == []


@pytest.mark.parametrize(
    ("response", "error", "match"),
    [
        (tool_call("delete_history"), AgentToolError, "unsupported tool 'delete_history'"),
        (tool_call(arguments={}), AgentToolError, "invalid arguments"),
        (
            tool_call(arguments={"name": "unknown-skill"}),
            AgentToolError,
            "load_skill failed for 'unknown-skill'",
        ),
        ({"message": {"role": "assistant", "content": ""}}, AgentProtocolError, "empty"),
        ({"message": {"role": "user", "content": "no"}}, AgentProtocolError, "assistant"),
        (
            {"message": {"role": "assistant", "tool_calls": {}}},
            AgentProtocolError,
            "invalid tool calls",
        ),
        (
            {"message": {"role": "assistant", "tool_calls": [{"function": {}}]}},
            AgentProtocolError,
            "malformed tool call",
        ),
    ],
)
def test_runtime_terminates_on_malformed_model_behavior(activities, response, error, match):
    with pytest.raises(error, match=match):
        make_runtime(ScriptedModelClient(response)).run("Plan tomorrow", activities)


def test_runtime_rejects_recommendation_without_loaded_skill_at_limit(activities):
    with pytest.raises(AgentProtocolError, match="before loading a skill"):
        make_runtime(ScriptedModelClient(final_response()), max_steps=1).run(
            "Plan tomorrow", activities
        )


def test_runtime_reports_client_error_without_exposing_client_message(activities):
    client = ScriptedModelClient(ConnectionError("secret-token=do-not-expose"))

    with pytest.raises(AgentClientError) as error:
        make_runtime(client).run("Plan tomorrow", activities)

    assert "step 1" in str(error.value)
    assert "ConnectionError" in str(error.value)
    assert "secret-token" not in str(error.value)
    assert error.value.__cause__ is None


def test_runtime_retries_invalid_recommendation_with_bounded_feedback(activities):
    client = ScriptedModelClient(
        tool_call(),
        {"message": {"role": "assistant", "content": "not-json"}},
        final_response(),
    )

    result = make_runtime(client, max_steps=3).run(
        "Based on my last workouts, what should I focus next", activities
    )

    assert result.source_skill == "plan-workout"
    assert len(client.requests) == 3
    feedback = client.requests[2].messages[-1]
    assert feedback["role"] == "user"
    assert "did not match" in feedback["content"]
    assert "not-json" not in feedback["content"]


def test_runtime_redirects_premature_wrapped_recommendation_to_skill_tool(activities):
    client = ScriptedModelClient(
        {
            "message": {
                "role": "assistant",
                "content": json.dumps({"workout_recommendation": {}}),
            }
        },
        tool_call(),
        final_response(),
    )

    result = make_runtime(client, max_steps=3).run(
        "Based on my last workouts, what should I focus next", activities
    )

    assert result.source_skill == "plan-workout"
    correction = client.requests[1].messages[-1]
    assert correction["role"] == "user"
    assert "Call load_skill" in correction["content"]
    assert client.requests[1].response_schema is None
    assert client.requests[2].response_schema is not None


def test_runtime_rejects_invalid_recommendation_at_step_limit(activities):
    client = ScriptedModelClient(
        tool_call(),
        {"message": {"role": "assistant", "content": json.dumps({})}},
    )

    with pytest.raises(AgentProtocolError, match="invalid workout recommendation"):
        make_runtime(client, max_steps=2).run("Plan tomorrow", activities)


def test_runtime_stops_at_configured_step_limit(activities):
    client = ScriptedModelClient(tool_call(), tool_call(), final_response())

    with pytest.raises(AgentIterationLimitError, match="within 2 steps"):
        make_runtime(client, max_steps=2).run("Plan tomorrow", activities)

    assert len(client.requests) == 2
