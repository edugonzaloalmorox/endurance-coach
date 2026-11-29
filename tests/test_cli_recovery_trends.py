"""CLI integration test for local recovery-trend reporting."""

import json
from datetime import date, timedelta
from pathlib import Path

from endurance_coach import cli
from endurance_coach.domain import WellnessObservation
from endurance_coach.storage import initialize_database, store_coros_wellness


def test_recovery_trends_reads_local_wellness_without_inference(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    database = tmp_path / "coach.sqlite3"
    as_of = date(2026, 11, 29)
    initialize_database(database)
    observations = tuple(
        WellnessObservation(
            date=as_of - timedelta(days=offset),
            source="synthetic",
            hrv_ms=54 if offset < 7 else 50,
        )
        for offset in range(28)
    )
    store_coros_wellness(database, observations, synced_through=as_of)
    monkeypatch.setenv("ENDURANCE_COACH_DB_PATH", str(database))
    monkeypatch.setenv("ENDURANCE_COACH_LOGFIRE_ENABLED", "false")

    result = cli.main(["recovery-trends", "--as-of", as_of.isoformat()])

    payload = json.loads(capsys.readouterr().out)
    assert result == 0
    assert payload["signals"][0]["signal"] == "sleep"
    assert payload["signals"][0]["status"] == "unavailable"
    assert payload["signals"][1]["signal"] == "hrv"
    assert payload["signals"][1]["status"] == "available"
    assert payload["signals"][1]["absolute_change"] == 4.0
    assert payload["signals"][1]["sources"] == [
        {
            "source": "synthetic",
            "observation_count": 28,
            "baseline_sample_size": 21,
            "recent_sample_size": 7,
        }
    ]
