"""PlantGraph command line. Run `python -m plantgraph --help`."""

import argparse
import logging
from pathlib import Path

import httpx

from plantgraph.build import build_model
from plantgraph.config import database_url, historian_url, load_config, mqtt_host, mqtt_port
from plantgraph.db import connect, create_schema, drop_schema, start_run
from plantgraph.extract_alarms import AlarmReceiver, forget_waiting_alarms
from plantgraph.extract_files import load_csv, load_reading_files
from plantgraph.extract_historian import HistorianClient, as_of_or_now, load_new_readings
from plantgraph.linking import ReviewError, approve, pending_reviews, reject


def init_db(args, config) -> None:
    with connect(database_url()) as conn:
        create_schema(conn)
    print("Database schema is ready.")


def reset_db(args, config) -> None:
    """Start with an empty database. Asks first if there is something to lose."""
    with connect(database_url()) as conn:
        exists = conn.execute("SELECT to_regclass('ops.run_log') AS name").fetchone()["name"]
        runs = (
            conn.execute("SELECT count(*) AS n FROM ops.run_log").fetchone()["n"] if exists else 0
        )
        if runs and not args.yes:
            print(f"WARNING: this deletes all PlantGraph data in the database ({runs} runs),")
            print("including review decisions. The source files are not touched.")
            try:
                answer = input("Type 'yes' to continue: ")
            except EOFError:
                answer = ""
            if answer.strip().lower() != "yes":
                raise SystemExit("Stopped. Nothing was deleted.")
        drop_schema(conn)
        create_schema(conn)
    print("The database is empty and ready.")


def files(args, config) -> None:
    """SAP-style CSV files, and with --readings also the historical readings."""
    with start_run(database_url(), "files") as run:
        for source in ("functional_locations", "work_orders"):
            load_csv(run, args.folder / f"{source}.csv", source, config["files"][source])
        if args.readings:
            source = "historian_tags"
            load_csv(run, args.folder / f"{source}.csv", source, config["files"][source])
            load_reading_files(
                run,
                args.folder / "readings",
                config["files"]["readings"],
                config["database"]["workers"],
            )


def historian(args, config) -> None:
    """New and late readings over REST, since each sensor's watermark."""
    with (
        start_run(database_url(), "historian") as run,
        httpx.Client(base_url=historian_url(), timeout=30) as http,
    ):
        client = HistorianClient(http, config["historian"])
        load_new_readings(run, client, config, as_of_or_now(args.as_of))
        print(f"Requests repeated after an error: {client.retries}")


def alarms(args, config) -> None:
    """Alarms over MQTT."""
    if args.discard_waiting:
        forget_waiting_alarms(config["mqtt"], mqtt_host(), mqtt_port())
    with start_run(database_url(), "alarms") as run, run.timed("receive alarms") as counts:
        receiver = AlarmReceiver(run, config["mqtt"], mqtt_host(), mqtt_port())
        counts.update(receiver.receive(args.idle_seconds))


def build(args, config) -> None:
    """Clean, check, quarantine, load and link everything that is new in raw."""
    with start_run(database_url(), "build") as run:
        build_model(run, config)


def review(args, config) -> None:
    if args.action == "list":
        with connect(database_url()) as conn:
            reviews = pending_reviews(conn, args.limit)
        for item in reviews:
            print(
                f"#{item['review_id']}  {item['source_system']}  "
                f"{item['source_tag']!r}  ({item['reason']})"
            )
            for candidate in item["candidates"]:
                print(
                    f"      {candidate['asset_id']:<16} {candidate['confidence']:.2f}  "
                    f"{candidate['why']}"
                )
        print(
            f"{len(reviews)} shown. Decide with: review approve ID [--asset ID] | review reject ID"
        )
        return
    if args.review_id is None:
        raise SystemExit(f"review {args.action} needs a review id")
    try:
        with start_run(database_url(), f"review {args.action}") as run:
            if args.action == "approve":
                asset_id = approve(run, args.review_id, args.asset)
                print(f"Review {args.review_id} approved: linked to {asset_id}")
            else:
                reject(run, args.review_id)
                print(f"Review {args.review_id} rejected")
    except ReviewError as error:
        raise SystemExit(str(error)) from None


def status(args, config) -> None:
    """A short overview of what is in the database."""
    with connect(database_url()) as conn:
        for title, query in (
            ("Rows in the model", _MODEL_COUNTS),
            ("Quarantined rows", _QUARANTINE_COUNTS),
            ("Open incidents", _INCIDENT_COUNTS),
            ("Tag matching", _MATCH_COUNTS),
        ):
            print(title)
            for row in conn.execute(query):
                print(f"  {row['name']:<24} {row['n']:>12,}")


_MODEL_COUNTS = """
    SELECT 'assets' AS name, count(*) AS n FROM model.assets
    UNION ALL SELECT 'timeseries', count(*) FROM model.timeseries
    UNION ALL SELECT 'datapoints', count(*) FROM model.datapoints
    UNION ALL SELECT '  of which late', count(*) FROM model.datapoints WHERE is_late
    UNION ALL SELECT 'events', count(*) FROM model.events
    UNION ALL SELECT 'work orders', count(*) FROM model.work_orders"""
_QUARANTINE_COUNTS = "SELECT check_name AS name, count(*) AS n FROM ops.quarantine GROUP BY 1"
_INCIDENT_COUNTS = """SELECT check_name AS name, count(*) AS n FROM ops.incidents
                      WHERE status = 'open' GROUP BY 1 ORDER BY 1"""
_MATCH_COUNTS = """
    SELECT 'linked, ' || method AS name, count(*) AS n FROM model.relationships GROUP BY 1
    UNION ALL
    SELECT 'review, ' || status, count(*) FROM ops.match_review GROUP BY 1 ORDER BY 1"""


def main() -> None:
    parser = argparse.ArgumentParser(prog="plantgraph", description="Industrial data integration")
    commands = parser.add_subparsers(required=True, metavar="command")

    def add(name, function, help_text):
        command = commands.add_parser(name, help=help_text)
        command.set_defaults(function=function)
        return command

    add("init-db", init_db, "create the database schema (safe to repeat)")
    command = add("reset-db", reset_db, "delete all data and create an empty schema")
    command.add_argument("--yes", action="store_true", help="do not ask")
    command = add("files", files, "load the CSV files of a source folder into raw")
    command.add_argument("folder", type=Path)
    command.add_argument("--readings", action="store_true", help="also bulk load the readings")
    command = add("historian", historian, "load new readings over REST into raw")
    command.add_argument("--as-of", help="simulated current time, e.g. 2026-11-01T12:00")
    command = add("alarms", alarms, "receive alarms over MQTT into raw")
    command.add_argument(
        "--idle-seconds", type=float, default=0, help="stop after this much silence (0 = never)"
    )
    command.add_argument(
        "--discard-waiting", action="store_true", help="first forget alarms kept by the broker"
    )
    add("build", build, "turn raw data into the model")
    command = add("review", review, "decide about tags the matcher was unsure of")
    command.add_argument("action", choices=["list", "approve", "reject"])
    command.add_argument("review_id", type=int, nargs="?")
    command.add_argument("--asset", help="approve with this asset instead of the best candidate")
    command.add_argument("--limit", type=int, default=20)
    add("status", status, "show what is in the database")

    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args.function(args, load_config())


if __name__ == "__main__":
    main()
