"""
Metlink Reliability Tracker - TRANSFORM step

Turns the raw minute-by-minute snapshots in data/staging/ into two clean,
analysis-ready tables for one service day:

  fact_stop_event  one row per trip per stop: scheduled time, observed time,
                   delay and on-time flags
  fact_trip        one row per trip: status (scheduled / cancelled ...),
                   when it was seen, and its delay summary

Run (from the project root, .venv active):
    python etl/transform.py                  # yesterday's service day
    python etl/transform.py --date 20261125  # a specific day
    python etl/transform.py --all            # every day in data/staging/

Output: data/clean/fact_stop_event_YYYYMMDD.csv and fact_trip_YYYYMMDD.csv
Log:    logs/transform_YYYYMMDD.log (includes the data quality report)
"""

import argparse
import logging
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

NZ_TZ = ZoneInfo("Pacific/Auckland")
STAGING_DIR = Path("data/staging")
GTFS_DIR = Path("data/raw/gtfs/current")
CLEAN_DIR = Path("data/clean")
LOG_DIR = Path("logs")

# --- Business rules (written down once, used everywhere) -------------------
ON_TIME_EARLIEST_S = -60   # up to 1 minute early still counts as on time
ON_TIME_LATEST_S = 300     # up to 5 minutes late still counts as on time
STALE_AFTER_S = 600        # a reading whose arrival is >10 min older than the
                           # poll is a stuck vehicle, not a real observation
MAX_SANE_DELAY_S = 2 * 60 * 60   # flag delays beyond +/- 2 hours

# GTFS-Realtime TripDescriptor.ScheduleRelationship codes
TRIP_STATUS = {0: "Scheduled", 1: "Added", 2: "Unscheduled", 3: "Cancelled",
               5: "Replacement", 6: "Duplicated", 7: "Deleted"}

log = logging.getLogger("transform")


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now(NZ_TZ).strftime("%Y%m%d")
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%Y-%m-%d %H:%M:%S")
    for handler in (logging.FileHandler(LOG_DIR / f"transform_{day}.log", encoding="utf-8"),
                    logging.StreamHandler()):
        handler.setFormatter(fmt)
        log.addHandler(handler)
    log.setLevel(logging.INFO)


# ---------------------------------------------------------------------------
# Read inputs
# ---------------------------------------------------------------------------
def read_staging_for(service_day: datetime) -> pd.DataFrame:
    """Trips after midnight belong to the previous service day, so read the
    file for that day AND the next morning's file."""
    files = [STAGING_DIR / f"tripupdates_{d:%Y%m%d}.csv"
             for d in (service_day, service_day + timedelta(days=1))]
    frames = [pd.read_csv(f, dtype=str) for f in files if f.exists()]
    if not frames:
        raise FileNotFoundError(f"No staging file for {service_day:%Y%m%d}")
    return pd.concat(frames, ignore_index=True)


def read_stop_times() -> pd.DataFrame:
    st = pd.read_csv(GTFS_DIR / "stop_times.txt", dtype=str,
                     usecols=["trip_id", "stop_sequence", "stop_id", "arrival_time"])
    # GTFS times can go past 24:00 (e.g. 25:10:00 = 1:10am next day), so keep
    # them as seconds after midnight of the service day
    hms = st["arrival_time"].str.split(":", expand=True).astype(int)
    st["scheduled_arrival_s"] = hms[0] * 3600 + hms[1] * 60 + hms[2]
    st["stop_sequence"] = st["stop_sequence"].astype(int)
    return st.drop(columns="arrival_time").rename(columns={"stop_id": "timetable_stop_id"})


# ---------------------------------------------------------------------------
# Transform
# ---------------------------------------------------------------------------
def to_nz(unix_seconds: pd.Series) -> pd.Series:
    return (pd.to_datetime(pd.to_numeric(unix_seconds, errors="coerce"), unit="s", utc=True)
              .dt.tz_convert(NZ_TZ))


def prepare(raw: pd.DataFrame) -> pd.DataFrame:
    df = raw.copy()
    df["poll_time_nz"] = pd.to_datetime(df["poll_time_nz"]).dt.tz_convert(NZ_TZ)
    df["service_date"] = pd.to_datetime(df["start_date"], format="%Y%m%d", errors="coerce")
    # Fallback if start_date is ever missing: poll date, minus a day before 3am
    fallback = (df["poll_time_nz"] - pd.Timedelta(hours=3)).dt.tz_localize(None).dt.normalize()
    df["service_date"] = df["service_date"].fillna(fallback)

    df["trip_status"] = (pd.to_numeric(df["trip_relationship"], errors="coerce")
                           .map(TRIP_STATUS).fillna(df["trip_relationship"]))
    df["stop_sequence"] = pd.to_numeric(df["stop_sequence"], errors="coerce").astype("Int64")
    df["delay_s"] = pd.to_numeric(df["arrival_delay_s"], errors="coerce")
    df["observed_arrival_nz"] = to_nz(df["arrival_time_unix"])

    # How old is the reading compared with when we asked?
    df["reading_age_s"] = (df["poll_time_nz"] - df["observed_arrival_nz"]).dt.total_seconds()
    df["is_stale"] = df["reading_age_s"] > STALE_AFTER_S
    df["is_prediction"] = df["reading_age_s"] < 0   # arrival still in the future
    return df


def build_fact_trip(df: pd.DataFrame) -> pd.DataFrame:
    df = df.sort_values("poll_time_nz")
    return (df.groupby(["service_date", "trip_id"], as_index=False)
              .agg(route_id=("route_id", "first"),
                   direction_id=("direction_id", "first"),
                   start_time=("start_time", "first"),
                   vehicle_id=("vehicle_id", "last"),
                   trip_status=("trip_status", "last"),
                   first_seen_nz=("poll_time_nz", "min"),
                   last_seen_nz=("poll_time_nz", "max"),
                   polls_seen=("poll_time_nz", "nunique")))


def build_fact_stop_event(df: pd.DataFrame, stop_times: pd.DataFrame) -> pd.DataFrame:
    usable = df[~df["is_stale"] & df["delay_s"].notna() & df["stop_sequence"].notna()]

    # The same trip + stop is reported in several polls; count them, then keep
    # the LATEST reading as the final answer for that stop
    keys = ["service_date", "trip_id", "stop_sequence"]
    readings = usable.groupby(keys).size().rename("readings")
    ev = (usable.sort_values("poll_time_nz")
                .drop_duplicates(keys, keep="last")
                .join(readings, on=keys))

    # Bring in the scheduled time from the timetable
    ev = ev.merge(stop_times.assign(stop_sequence=stop_times["stop_sequence"].astype("Int64")),
                  on=["trip_id", "stop_sequence"], how="left")
    ev["in_timetable"] = ev["scheduled_arrival_s"].notna()
    midnight = ev["service_date"].dt.tz_localize(NZ_TZ)
    ev["scheduled_arrival_nz"] = midnight + pd.to_timedelta(ev["scheduled_arrival_s"], unit="s")

    # Cross-check: observed - scheduled should equal Metlink's own delay figure
    ev["delay_check_s"] = ((ev["observed_arrival_nz"] - ev["scheduled_arrival_nz"])
                           .dt.total_seconds() - ev["delay_s"])

    ev["delay_min"] = (ev["delay_s"] / 60).round(2)
    ev["is_early"] = ev["delay_s"] < ON_TIME_EARLIEST_S
    ev["is_late"] = ev["delay_s"] > ON_TIME_LATEST_S
    ev["is_on_time"] = ~ev["is_early"] & ~ev["is_late"]
    ev["is_extreme_delay"] = ev["delay_s"].abs() > MAX_SANE_DELAY_S

    cols = ["service_date", "trip_id", "route_id", "direction_id", "stop_id",
            "stop_sequence", "vehicle_id", "scheduled_arrival_nz", "observed_arrival_nz",
            "delay_s", "delay_min", "is_on_time", "is_early", "is_late",
            "is_prediction", "is_extreme_delay", "in_timetable", "delay_check_s",
            "readings", "poll_time_nz"]
    return ev[cols].rename(columns={"poll_time_nz": "last_poll_nz"})


def add_trip_delay_summary(trips: pd.DataFrame, events: pd.DataFrame) -> pd.DataFrame:
    summary = (events.sort_values("stop_sequence")
                     .groupby(["service_date", "trip_id"])
                     .agg(stops_observed=("stop_sequence", "nunique"),
                          avg_delay_min=("delay_min", "mean"),
                          max_delay_min=("delay_min", "max"),
                          last_delay_min=("delay_min", "last"),
                          on_time_pct=("is_on_time", "mean")))
    trips = trips.join(summary, on=["service_date", "trip_id"])
    trips["stops_observed"] = trips["stops_observed"].fillna(0).astype(int)
    trips["on_time_pct"] = (trips["on_time_pct"] * 100).round(1)
    trips[["avg_delay_min", "max_delay_min", "last_delay_min"]] = \
        trips[["avg_delay_min", "max_delay_min", "last_delay_min"]].round(2)
    return trips


# ---------------------------------------------------------------------------
# Quality report
# ---------------------------------------------------------------------------
def quality_report(raw: pd.DataFrame, df: pd.DataFrame,
                   events: pd.DataFrame, trips: pd.DataFrame) -> None:
    n = len(df)
    lines = [
        f"Raw rows read:              {len(raw):,} from {df['poll_time_nz'].nunique()} polls",
        f"Rows for this service day:  {n:,}",
        f"Stale readings dropped:     {df['is_stale'].sum():,} ({df['is_stale'].mean():.1%})",
        f"Stop events (deduplicated): {len(events):,} (avg {events['readings'].mean():.1f} readings each)",
        f"Matched to timetable:       {events['in_timetable'].mean():.1%}",
        f"Delay cross-check within 60 s: {(events['delay_check_s'].abs() <= 60).mean():.1%} of matched",
        f"Extreme delays (> 2 h):     {events['is_extreme_delay'].sum():,}",
        f"Trips:                      {len(trips):,} "
        f"({trips['trip_status'].value_counts().to_dict()})",
        f"On-time %:                  {events['is_on_time'].mean():.1%} "
        f"(early {events['is_early'].mean():.1%}, late {events['is_late'].mean():.1%})",
    ]
    for line in lines:
        log.info("  %s", line)


def transform_day(service_day: datetime, stop_times: pd.DataFrame) -> None:
    raw = read_staging_for(service_day)
    df = prepare(raw)
    df = df[df["service_date"] == pd.Timestamp(service_day.date())]
    if df.empty:
        log.warning("No rows for service day %s", f"{service_day:%Y-%m-%d}")
        return

    events = build_fact_stop_event(df, stop_times)
    trips = add_trip_delay_summary(build_fact_trip(df), events)

    CLEAN_DIR.mkdir(parents=True, exist_ok=True)
    tag = f"{service_day:%Y%m%d}"
    events.to_csv(CLEAN_DIR / f"fact_stop_event_{tag}.csv", index=False)
    trips.to_csv(CLEAN_DIR / f"fact_trip_{tag}.csv", index=False)

    log.info("Service day %s -> %d stop events, %d trips",
             f"{service_day:%Y-%m-%d}", len(events), len(trips))
    quality_report(raw, df, events, trips)


def main() -> None:
    parser = argparse.ArgumentParser(description="Transform staging data into clean facts")
    parser.add_argument("--date", help="service day as YYYYMMDD (default: yesterday)")
    parser.add_argument("--all", action="store_true", help="every day in data/staging")
    args = parser.parse_args()
    setup_logging()

    if args.all:
        days = sorted({datetime.strptime(p.stem.split("_")[1], "%Y%m%d")
                       for p in STAGING_DIR.glob("tripupdates_*.csv")})
    elif args.date:
        days = [datetime.strptime(args.date, "%Y%m%d")]
    else:
        days = [datetime.now(NZ_TZ).replace(tzinfo=None) - timedelta(days=1)]
    days = [d.replace(hour=0, minute=0, second=0, microsecond=0) for d in days]

    log.info("Loading timetable stop times ...")
    stop_times = read_stop_times()
    for day in days:
        try:
            transform_day(day, stop_times)
        except FileNotFoundError as err:
            log.warning("%s", err)


if __name__ == "__main__":
    main()
