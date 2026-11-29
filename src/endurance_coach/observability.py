"""Bounded Logfire setup that excludes athlete data and command arguments."""

import logfire

from endurance_coach.config import ObservabilitySettings


def configure_observability(settings: ObservabilitySettings) -> logfire.Logfire | None:
    """Configure an isolated Logfire client when explicitly enabled.

    The caller records only allow-listed operational attributes. Argument inspection is disabled
    so questions, paths, credentials, activity records, and health data are not captured.

    Args:
        settings: Validated observability configuration.

    Returns:
        An isolated Logfire client, or ``None`` when observability is disabled.
    """
    if not settings.enabled:
        return None
    console = logfire.ConsoleOptions() if settings.console else False
    return logfire.configure(
        local=True,
        service_name="endurance-coach",
        service_version="0.1.0",
        environment=settings.environment,
        send_to_logfire=settings.send_to_logfire,
        console=console,
        inspect_arguments=False,
    )
