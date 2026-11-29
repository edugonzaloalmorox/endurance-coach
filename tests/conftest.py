import pytest

from endurance_coach.fixtures import synthetic_activities


@pytest.fixture(autouse=True)
def disable_developer_observability(monkeypatch):
    """Keep developer-local Logfire settings out of automated test output."""
    monkeypatch.setenv("ENDURANCE_COACH_LOGFIRE_ENABLED", "false")


@pytest.fixture
def activities():
    return synthetic_activities()
