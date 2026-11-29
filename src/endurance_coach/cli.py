"""Command-line entry point for safe, implemented project operations."""

import argparse
import json
from datetime import date, timedelta
from pathlib import Path

from endurance_coach.analysis import (
    MissingTrainingDataError,
    calculate_recovery_trends,
    summarize_training,
)
from endurance_coach.config import (
    CorosSettings,
    IntervalsSettings,
    ObservabilitySettings,
    OllamaSettings,
    StorageSettings,
)
from endurance_coach.fixtures import synthetic_activities, write_synthetic_activities
from endurance_coach.ingestion import FitIngestionError
from endurance_coach.integrations import CorosClient, CorosError, IntervalsClient, IntervalsError
from endurance_coach.llm import AgentRuntime, AgentRuntimeError, OllamaChatClient
from endurance_coach.observability import configure_observability
from endurance_coach.services import (
    CorosWellnessSyncError,
    IntervalsSyncError,
    import_fit_archive,
    sync_coros_wellness,
    sync_intervals_activities,
)
from endurance_coach.skills import SkillLoader
from endurance_coach.storage import (
    StorageError,
    database_status,
    initialize_database,
    inspect_database,
    load_recent_training_activities,
    load_wellness_observations,
)


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an ISO date (YYYY-MM-DD)") from exc


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser for implemented local operations.

    Returns:
        Configured argument parser.
    """
    parser = argparse.ArgumentParser(prog="endurance-coach")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("config", help="show the resolved local-model configuration")
    ask = subparsers.add_parser(
        "ask", help="answer a coaching question from recent local training data"
    )
    ask.add_argument("question", help="coaching question for the local model")
    ask.add_argument(
        "--limit",
        type=_positive_int,
        default=50,
        help="maximum recent training activities to analyze, up to 500 (default: 50)",
    )
    coros = subparsers.add_parser(
        "coros", help="access supplementary recovery data through read-only COROS MCP tools"
    )
    coros_commands = coros.add_subparsers(dest="coros_command", required=True)
    coros_commands.add_parser(
        "discover", help="authorize if needed and show allowed available tools"
    )
    recovery = coros_commands.add_parser(
        "recovery", help="retrieve a bounded supplementary recovery snapshot"
    )
    recovery.add_argument(
        "--days",
        type=_positive_int,
        default=7,
        help="number of recent days, from 1 through 30 (default: 7)",
    )
    wellness_sync = coros_commands.add_parser(
        "sync-wellness",
        help="incrementally normalize and store sleep, HRV, and resting heart rate",
    )
    wellness_sync.add_argument(
        "--days",
        type=_positive_int,
        help="explicit lookback from 1 through 30 days (default: incremental)",
    )
    recovery_trends = subparsers.add_parser(
        "recovery-trends",
        help="compare recent local recovery signals with their preceding baseline",
    )
    recovery_trends.add_argument(
        "--as-of",
        type=_iso_date,
        default=date.today(),
        help="inclusive analysis date (default: today)",
    )
    recovery_trends.add_argument("--recent-days", type=_positive_int, default=7)
    recovery_trends.add_argument("--baseline-days", type=_positive_int, default=21)
    database = subparsers.add_parser("db", help="manage the local training database")
    database_commands = database.add_subparsers(dest="database_command", required=True)
    database_commands.add_parser("init", help="initialize or upgrade the local database")
    database_commands.add_parser("status", help="show safe schema and row-count status")
    inspect = database_commands.add_parser(
        "inspect", help="show recent normalized activities without GPS tracks"
    )
    inspect.add_argument(
        "--limit",
        type=_positive_int,
        default=20,
        help="maximum recent activities to show, up to 100 (default: 20)",
    )
    import_fit = database_commands.add_parser(
        "import-fit", help="import FIT and FIT.GZ activities from a local archive"
    )
    import_fit.add_argument(
        "archive",
        type=Path,
        nargs="?",
        help="archive root (defaults to ENDURANCE_COACH_ARCHIVE_PATH)",
    )
    import_fit.add_argument(
        "--dry-run",
        action="store_true",
        help="discover and parse inputs without changing the database",
    )
    import_fit.add_argument(
        "--metadata-csv",
        type=Path,
        help="Strava-style activities.csv inside the archive (auto-detected at archive root)",
    )
    import_fit.add_argument(
        "--max-file-mib",
        type=_positive_int,
        default=128,
        help="maximum compressed or plain artifact size (default: 128)",
    )
    import_fit.add_argument(
        "--max-content-mib",
        type=_positive_int,
        default=1024,
        help="maximum decompressed FIT payload size (default: 1024)",
    )
    sync_intervals = database_commands.add_parser(
        "sync-intervals",
        help="incrementally retrieve and store read-only Intervals.icu summaries",
    )
    sync_intervals.add_argument(
        "--oldest",
        type=_iso_date,
        help="initial or explicit inclusive start date (YYYY-MM-DD)",
    )
    sync_intervals.add_argument(
        "--newest",
        type=_iso_date,
        help="inclusive end date (defaults to today)",
    )
    metrics = subparsers.add_parser("metrics", help="summarize the bundled synthetic rides")
    metrics.add_argument("--ftp", type=int, default=250)
    generate = subparsers.add_parser("generate-data", help="write deterministic sample rides")
    generate.add_argument(
        "destination", type=Path, nargs="?", default=Path("data/synthetic_activities.json")
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute one CLI command.

    Args:
        argv: Optional arguments excluding the executable name.

    Returns:
        Zero on success or two for a safely reported storage failure.
    """
    args = build_parser().parse_args(argv)
    observability = configure_observability(ObservabilitySettings.from_env())
    if observability is None:
        return _run_command(args)
    with observability.span("endurance coach CLI command", command=args.command):
        return _run_command(args)


def _run_command(args: argparse.Namespace) -> int:
    """Run a parsed command without recording arguments or result payloads."""
    if args.command == "config":
        print(OllamaSettings.from_env().model_dump_json(indent=2))
    elif args.command == "coros":
        try:
            client = CorosClient(CorosSettings.from_env())
            if args.coros_command == "discover":
                result = client.discover_tools()
            elif args.coros_command == "recovery":
                result = client.recovery_snapshot(args.days)
            else:
                if args.days is not None and args.days > 30:
                    raise ValueError("COROS wellness days must be between 1 and 30")
                result = sync_coros_wellness(
                    StorageSettings.from_env().database_path,
                    client,
                    days=args.days,
                )
        except (CorosError, CorosWellnessSyncError, StorageError, ValueError) as exc:
            print(json.dumps({"error": str(exc)}))
            return 2
        if hasattr(result, "model_dump_json"):
            print(result.model_dump_json(indent=2))
        else:
            print(json.dumps(result.as_dict(), indent=2, sort_keys=True))
    elif args.command == "ask":
        storage_settings = StorageSettings.from_env()
        ollama_settings = OllamaSettings.from_env()
        try:
            if args.limit > 500:
                raise ValueError("training activity limit must be between 1 and 500")
            activities = load_recent_training_activities(
                storage_settings.database_path,
                limit=min(args.limit, ollama_settings.max_context_activities),
            )
            as_of = date.today()
            recovery_recent_days = 7
            recovery_baseline_days = 21
            observations = load_wellness_observations(
                storage_settings.database_path,
                oldest=as_of
                - timedelta(days=recovery_recent_days + recovery_baseline_days - 1),
                newest=as_of,
            )
            recovery_trends = calculate_recovery_trends(
                observations,
                as_of_date=as_of,
                recent_days=recovery_recent_days,
                baseline_days=recovery_baseline_days,
            )
            recommendation = AgentRuntime(
                settings=ollama_settings,
                skill_loader=SkillLoader(Path("coach_skills")),
                client=OllamaChatClient(ollama_settings.host),
            ).run(
                args.question,
                activities,
                recovery_trends=recovery_trends,
                current_date=as_of,
            )
        except (
            AgentRuntimeError,
            MissingTrainingDataError,
            StorageError,
            ValueError,
        ) as exc:
            print(json.dumps({"error": str(exc)}))
            return 2
        print(recommendation.model_dump_json(indent=2))
    elif args.command == "recovery-trends":
        try:
            if (
                args.recent_days > 90
                or args.baseline_days > 365
                or args.recent_days + args.baseline_days > 367
            ):
                raise ValueError("recovery trend windows exceed supported bounds")
            oldest = args.as_of - timedelta(
                days=max(366, args.recent_days + args.baseline_days) - 1
            )
            observations = load_wellness_observations(
                StorageSettings.from_env().database_path,
                oldest=oldest,
                newest=args.as_of,
            )
            report = calculate_recovery_trends(
                observations,
                as_of_date=args.as_of,
                recent_days=args.recent_days,
                baseline_days=args.baseline_days,
            )
        except (StorageError, ValueError) as exc:
            print(json.dumps({"error": str(exc)}))
            return 2
        print(report.model_dump_json(indent=2))
    elif args.command == "db":
        settings = StorageSettings.from_env()
        try:
            if args.database_command == "import-fit":
                archive = args.archive or settings.archive_path
                if archive is None:
                    raise FitIngestionError("archive_not_configured")
                summary = import_fit_archive(
                    archive,
                    settings.database_path,
                    dry_run=args.dry_run,
                    metadata_csv=args.metadata_csv,
                    max_raw_bytes=args.max_file_mib * 1024 * 1024,
                    max_content_bytes=args.max_content_mib * 1024 * 1024,
                )
                print(json.dumps(summary.as_dict(), indent=2, sort_keys=True))
                return 0 if summary.failed == 0 and summary.metadata_failed == 0 else 1
            if args.database_command == "sync-intervals":
                intervals_settings = IntervalsSettings.from_env()
                summary = sync_intervals_activities(
                    settings.database_path,
                    IntervalsClient(intervals_settings),
                    oldest=args.oldest,
                    newest=args.newest,
                )
                print(json.dumps(summary.as_dict(), indent=2, sort_keys=True))
                return 0
            if args.database_command == "inspect":
                inspection = inspect_database(settings.database_path, limit=args.limit)
                print(json.dumps(inspection.as_dict(), indent=2, sort_keys=True))
                return 0
            status = (
                initialize_database(settings.database_path)
                if args.database_command == "init"
                else database_status(settings.database_path)
            )
        except (
            FitIngestionError,
            IntervalsError,
            IntervalsSyncError,
            StorageError,
            ValueError,
        ) as exc:
            print(json.dumps({"error": str(exc)}))
            return 2
        print(json.dumps(status.as_dict(), indent=2, sort_keys=True))
    elif args.command == "metrics":
        print(summarize_training(synthetic_activities(), args.ftp).model_dump_json(indent=2))
    elif args.command == "generate-data":
        write_synthetic_activities(args.destination)
        print(f"Wrote synthetic activities to {args.destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
