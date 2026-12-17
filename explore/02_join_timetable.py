"""
Metlink Reliability Tracker - Step 2 exploration: give the live data real names.

Joins today's staging file (live delays) to the static timetable, so internal
codes like route 1100 / stop 9360 become "110" / a real stop name, and prints:
  - how many live trips matched the timetable (a data quality check)
  - the routes with the highest average delay so far today

Run after extract_static.py has downloaded the timetable:
    python explore/02_join_timetable.py
"""

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

NZ_TZ = ZoneInfo("Pacific/Auckland")
GTFS = Path("data/raw/gtfs/current")
STAGING = Path("data/staging")

# GTFS route_type codes -> mode names (712 = school bus, an extended code)
MODES = {"2": "Train", "3": "Bus", "4": "Ferry", "5": "Cable car", "712": "School bus"}


def latest_staging_file() -> Path:
    files = sorted(STAGING.glob("tripupdates_*.csv"))
    if not files:
        raise SystemExit("No staging files yet. Run etl/extract_realtime.py first.")
    return files[-1]


def main() -> None:
    path = latest_staging_file()
    live = pd.read_csv(path, dtype={"trip_id": str, "route_id": str, "stop_id": str})
    print(f"Live data: {path.name}, {len(live):,} rows from "
          f"{live['poll_time_nz'].nunique()} polls")

    routes = pd.read_csv(GTFS / "routes.txt", dtype=str,
                         usecols=["route_id", "route_short_name", "route_long_name", "route_type"])
    stops = pd.read_csv(GTFS / "stops.txt", dtype=str, usecols=["stop_id", "stop_name"])
    trips = pd.read_csv(GTFS / "trips.txt", dtype=str, usecols=["trip_id", "trip_headsign"])
    routes["mode"] = routes["route_type"].map(MODES).fillna("Other")

    df = (live.merge(routes, on="route_id", how="left")
              .merge(stops, on="stop_id", how="left")
              .merge(trips, on="trip_id", how="left"))

    # Data quality: did every live code find a match in the timetable?
    print("\nMatch rate to timetable:")
    for col, label in [("route_short_name", "routes"), ("stop_name", "stops"),
                       ("trip_headsign", "trips")]:
        print(f"  {label:<7} {df[col].notna().mean():.1%}")

    # Keep the latest snapshot per trip and stop (one trip is seen many times)
    df["arrival_delay_min"] = df["arrival_delay_s"] / 60
    latest = (df.sort_values("poll_time_nz")
                .drop_duplicates(["trip_id", "stop_id"], keep="last"))

    summary = (latest.groupby(["mode", "route_short_name"])
                     .agg(trips=("trip_id", "nunique"),
                          avg_delay_min=("arrival_delay_min", "mean"),
                          on_time_pct=("arrival_delay_min",
                                       lambda s: s.between(-1, 5).mean() * 100))
                     .query("trips >= 3")
                     .sort_values("avg_delay_min", ascending=False)
                     .round(1))

    print("\nMost delayed routes so far today (at least 3 trips observed):")
    print(summary.head(10).to_string())

    print("\nExample rows with real names:")
    cols = ["route_short_name", "trip_headsign", "stop_name", "arrival_delay_min"]
    print(latest[cols].head(8).round(1).to_string(index=False))


if __name__ == "__main__":
    main()
