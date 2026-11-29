"""Tests for privacy-preserving Logfire configuration and CLI tracing."""

from contextlib import contextmanager

import pytest

from endurance_coach import cli
from endurance_coach.config import ObservabilitySettings
from endurance_coach.observability import configure_observability


def test_observability_is_disabled_by_default(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    for name in (
        "ENDURANCE_COACH_LOGFIRE_ENABLED",
        "ENDURANCE_COACH_LOGFIRE_SEND_TO_LOGFIRE",
        "ENDURANCE_COACH_LOGFIRE_CONSOLE",
        "ENDURANCE_COACH_ENVIRONMENT",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = ObservabilitySettings.from_env()

    assert settings == ObservabilitySettings(
        enabled=False,
        send_to_logfire=False,
        console=True,
        environment="local",
    )
    assert configure_observability(settings) is None


def test_observability_requires_explicit_boolean_values(monkeypatch) -> None:
    monkeypatch.setenv("ENDURANCE_COACH_LOGFIRE_ENABLED", "sometimes")

    with pytest.raises(ValueError, match="must be a boolean"):
        ObservabilitySettings.from_env()


def test_logfire_configuration_disables_argument_inspection(monkeypatch) -> None:
    sentinel = object()
    observed = {}

    def fake_configure(**kwargs):
        observed.update(kwargs)
        return sentinel

    monkeypatch.setattr("endurance_coach.observability.logfire.configure", fake_configure)

    result = configure_observability(
        ObservabilitySettings(
            enabled=True,
            send_to_logfire=False,
            console=False,
            environment="test",
        )
    )

    assert result is sentinel
    assert observed == {
        "local": True,
        "service_name": "endurance-coach",
        "service_version": "0.1.0",
        "environment": "test",
        "send_to_logfire": False,
        "console": False,
        "inspect_arguments": False,
    }


def test_cli_span_records_command_only(monkeypatch, capsys) -> None:
    observed = {}

    class FakeLogfire:
        @contextmanager
        def span(self, message, **attributes):
            observed.update(message=message, attributes=attributes)
            yield

    monkeypatch.setattr(cli, "configure_observability", lambda settings: FakeLogfire())

    assert cli.main(["metrics", "--ftp", "251"]) == 0

    assert observed == {
        "message": "endurance coach CLI command",
        "attributes": {"command": "metrics"},
    }
    assert '"ftp_watts": 251' in capsys.readouterr().out
