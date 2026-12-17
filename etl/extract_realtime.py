"""
Metlink Reliability Tracker - EXTRACT step (live data collection)

Polls Metlink's GTFS-Realtime Trip Updates feed on a timer and appends every
snapshot to a daily CSV file in data/staging/. Each row is one active trip at
one moment: which stop it is at or near, and how late it is.

How to run (from the project root, with .venv active):
    python etl/extract_realtime.py                  # every 60 s until Ctrl+C
    python etl/extract_realtime.py --interval 120   # every 2 minutes
    python etl/extract_realtime.py --once           # one pull, then stop
    (Windows Task Scheduler runs the --once version every 2 minutes)

Collection only happens during service hours (default 05:30 to 00:30 NZ time).
Outside those hours a --once run exits quietly, and the loop just waits.

Output:
    data/staging/tripupdates_YYYYMMDD.csv   one file per day (NZ time)
    logs/extract_YYYYMMDD.log               what happened on every poll
"""

import argparse
import logging
import os
import sys
import time
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from dotenv import load_dotenv
from google.protobuf.json_format import MessageToDict
from google.transit import gtfs_realtime_pb2

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
load_dotenv()
API_KEY = os.getenv("METLINK_API_KEY")
URL = "https://api.opendata.metlink.org.nz/v1/gtfs-rt/tripupdates"
NZ_TZ = ZoneInfo("Pacific/Auckland")

STAGING_DIR = Path("data/staging")
LOG_DIR = Path("logs")

# Service hours to collect in (NZ time). The window can cross midnight.
ACTIVE_FROM = dtime(5, 30)
ACTIVE_TO = dtime(0, 30)

MAX_RETRIES = 3          # tries per poll before giving up on that poll
RETRY_WAIT_SECONDS = 5   # wait 5 s, then 10 s, then 20 s between tries

# Fixed column order, so every day's CSV has the same layout
COLUMNS = [
    "poll_time_nz", "feed_timestamp", "entity_id",
    "trip_id", "route_id", "direction_id", "start_date", "start_time",
    "trip_relationship", "vehicle_id",
    "stop_id", "stop_sequence", "stop_relationship",
    "arrival_delay_s", "arrival_time_unix",
    "departure_delay_s", "departure_time_unix",
    "update_timestamp",
]

log = logging.getLogger("extract")


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now(NZ_TZ).strftime("%Y%m%d")
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
    file_handler = logging.FileHandler(LOG_DIR / f"extract_{day}.log", encoding="utf-8")
    file_handler.setFormatter(fmt)
    log.setLevel(logging.INFO)
    log.addHandler(file_handler)
    # When run in the background (pythonw.exe) there is no console to print to
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(fmt)
        log.addHandler(console)


def in_service_hours(now: datetime) -> bool:
    """True if now is inside the collection window (handles crossing midnight)."""
    t = now.time()
    if ACTIVE_FROM <= ACTIVE_TO:
        return ACTIVE_FROM <= t < ACTIVE_TO
    return t >= ACTIVE_FROM or t < ACTIVE_TO


# ---------------------------------------------------------------------------
# Call the API (with retries)
# ---------------------------------------------------------------------------
def fetch_feed(session: requests.Session) -> dict:
    """Return the feed as a dictionary. Retries on network errors and 5xx/429."""
    wait = RETRY_WAIT_SECONDS
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = session.get(URL, headers={"x-api-key": API_KEY}, timeout=30)
            if response.status_code in (401, 403):
                # A bad key will not fix itself, so stop straight away
                raise SystemExit(f"API key rejected ({response.status_code}). Check .env.")
            response.raise_for_status()

            if "json" in response.headers.get("Content-Type", ""):
                return response.json()
            feed = gtfs_realtime_pb2.FeedMessage()
            feed.ParseFromString(response.content)
            return MessageToDict(feed, preserving_proto_field_name=True)

        except (requests.RequestException, ValueError) as err:
            if attempt == MAX_RETRIES:
                raise
            log.warning("Attempt %d failed (%s). Retrying in %d s", attempt, err, wait)
            time.sleep(wait)
            wait *= 2
    return {}


# ---------------------------------------------------------------------------
# Flatten the feed into rows (light clean-up only; the real
# transform happens later, so staging stays close to the source)
# ---------------------------------------------------------------------------
def as_list(value) -> list:
    """Metlink sends one stop update as an object, several as a list."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def feed_to_rows(feed: dict, poll_time: str) -> list[dict]:
    feed_ts = (feed.get("header") or {}).get("timestamp")
    rows = []
    for entity in feed.get("entity", []):
        tu = entity.get("trip_update")
        if not tu:
            continue
        trip = tu.get("trip", {})
        base = {
            "poll_time_nz": poll_time,
            "feed_timestamp": feed_ts,
            "entity_id": entity.get("id"),
            "trip_id": trip.get("trip_id"),
            "route_id": trip.get("route_id"),
            "direction_id": trip.get("direction_id"),
            "start_date": trip.get("start_date"),
            "start_time": trip.get("start_time"),
            "trip_relationship": trip.get("schedule_relationship", 0),
            "vehicle_id": (tu.get("vehicle") or {}).get("id"),
            "update_timestamp": tu.get("timestamp"),
        }
        stop_updates = as_list(tu.get("stop_time_update"))
        if not stop_updates:
            rows.append(base)
            continue
        for stu in stop_updates:
            arrival = stu.get("arrival") or {}
            departure = stu.get("departure") or {}
            rows.append({
                **base,
                "stop_id": stu.get("stop_id"),
                "stop_sequence": stu.get("stop_sequence"),
                "stop_relationship": stu.get("schedule_relationship", 0),
                "arrival_delay_s": arrival.get("delay"),
                "arrival_time_unix": arrival.get("time"),
                "departure_delay_s": departure.get("delay"),
                "departure_time_unix": departure.get("time"),
            })
    return rows


# ---------------------------------------------------------------------------
# Save to the daily staging file
# ---------------------------------------------------------------------------
def append_to_staging(rows: list[dict], now: datetime) -> Path:
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    path = STAGING_DIR / f"tripupdates_{now.strftime('%Y%m%d')}.csv"
    df = pd.DataFrame(rows).reindex(columns=COLUMNS)
    df.to_csv(path, mode="a", header=not path.exists(), index=False)
    return path


def run_once(session: requests.Session) -> int:
    now = datetime.now(NZ_TZ)
    started = time.monotonic()
    feed = fetch_feed(session)
    rows = feed_to_rows(feed, now.isoformat(timespec="seconds"))
    if not rows:
        log.info("Poll OK: feed empty (no trips running)")
        return 0
    path = append_to_staging(rows, now)
    log.info("Poll OK: %d trips -> %s (%.1f s)", len(rows), path.name,
             time.monotonic() - started)
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect Metlink live trip updates")
    parser.add_argument("--interval", type=int, default=60,
                        help="seconds between polls (default 60, minimum 30)")
    parser.add_argument("--once", action="store_true", help="poll once and stop")
    args = parser.parse_args()

    if not API_KEY:
        raise SystemExit("No API key found. Put METLINK_API_KEY=... in your .env file.")

    setup_logging()
    session = requests.Session()

    if args.once:
        if not in_service_hours(datetime.now(NZ_TZ)):
            return  # outside service hours: exit quietly, nothing to log
        try:
            run_once(session)
        except SystemExit:
            raise
        except Exception:
            log.exception("Poll failed")
        return

    interval = max(args.interval, 30)
    log.info("Starting collection every %d s. Press Ctrl+C to stop.", interval)
    polls = failures = total_rows = 0
    try:
        while True:
            started = time.monotonic()
            if not in_service_hours(datetime.now(NZ_TZ)):
                time.sleep(interval)
                continue
            polls += 1
            try:
                total_rows += run_once(session)
            except SystemExit:
                raise
            except Exception:
                failures += 1
                log.exception("Poll %d failed; will try again next round", polls)
            # Sleep only for what is left of the interval
            time.sleep(max(0, interval - (time.monotonic() - started)))
    except KeyboardInterrupt:
        log.info("Stopped by user. Polls: %d, failed: %d, rows saved: %d",
                 polls, failures, total_rows)


if __name__ == "__main__":
    main()
