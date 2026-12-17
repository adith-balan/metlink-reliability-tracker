"""
Metlink Reliability Tracker - Step 1: first call to the live Trip Updates feed.

What this script does:
  1. Calls Metlink's GTFS-Realtime Trip Updates API with your API key
  2. Turns the feed into a flat table (one row per trip per stop update)
  3. Prints a quick summary so you can see what the data looks like
  4. Saves a CSV and a raw JSON sample into data/raw/ for you to explore

Run it from the project root folder:
    python explore/01_first_api_call.py
"""

import json
import os
from datetime import datetime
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
load_dotenv()  # reads METLINK_API_KEY from the .env file
API_KEY = os.getenv("METLINK_API_KEY")
URL = "https://api.opendata.metlink.org.nz/v1/gtfs-rt/tripupdates"
NZ_TZ = ZoneInfo("Pacific/Auckland")
RAW_DIR = Path("data/raw")


# ---------------------------------------------------------------------------
# 1. EXTRACT - call the API
# ---------------------------------------------------------------------------
def fetch_feed() -> tuple[dict, str]:
    """Call the API and return the feed as a Python dictionary.

    The API can answer in protobuf (compact binary) or JSON, so we handle both
    and convert them to the same dictionary shape.
    """
    if not API_KEY:
        raise SystemExit("No API key found. Put METLINK_API_KEY=... in your .env file.")

    response = requests.get(URL, headers={"x-api-key": API_KEY}, timeout=30)
    response.raise_for_status()  # stops with a clear error on 401/403/429 etc.

    content_type = response.headers.get("Content-Type", "")
    if "json" in content_type:
        return response.json(), "json"

    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(response.content)
    # preserving_proto_field_name=True keeps snake_case names like trip_update
    return MessageToDict(feed, preserving_proto_field_name=True), "protobuf"


# ---------------------------------------------------------------------------
# 2. TRANSFORM - flatten the nested feed into rows
# ---------------------------------------------------------------------------
def feed_to_rows(feed: dict) -> list[dict]:
    rows = []
    for entity in feed.get("entity", []):
        trip_update = entity.get("trip_update")
        if not trip_update:
            continue

        trip = trip_update.get("trip", {})
        base = {
            "entity_id": entity.get("id"),
            "trip_id": trip.get("trip_id"),
            "route_id": trip.get("route_id"),
            "start_date": trip.get("start_date"),
            "start_time": trip.get("start_time"),
            # Missing means SCHEDULED (the GTFS default value is left out)
            "trip_relationship": trip.get("schedule_relationship", "SCHEDULED"),
            "vehicle_id": trip_update.get("vehicle", {}).get("id"),
            "update_timestamp": trip_update.get("timestamp"),
        }

        stop_updates = trip_update.get("stop_time_update", [])
        # Metlink's JSON sends a single stop update as one object, not a list.
        # Wrap it in a list so the loop below works either way.
        if isinstance(stop_updates, dict):
            stop_updates = [stop_updates]
        if not stop_updates:  # e.g. a cancelled trip with no stop detail
            rows.append(base)
            continue

        for stu in stop_updates:
            arrival = stu.get("arrival", {})
            departure = stu.get("departure", {})
            rows.append({
                **base,
                "stop_id": stu.get("stop_id"),
                "stop_sequence": stu.get("stop_sequence"),
                "arrival_delay_s": arrival.get("delay"),
                "arrival_time_unix": arrival.get("time"),
                "departure_delay_s": departure.get("delay"),
                "stop_relationship": stu.get("schedule_relationship", "SCHEDULED"),
            })
    return rows


def clean(df: pd.DataFrame) -> pd.DataFrame:
    # Protobuf-to-dict gives big integers as text, so convert them to numbers
    for col in ["stop_sequence", "arrival_delay_s", "departure_delay_s",
                "arrival_time_unix", "update_timestamp"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    # Unix seconds -> New Zealand local time
    for src, dst in [("arrival_time_unix", "arrival_time_nz"),
                     ("update_timestamp", "update_time_nz")]:
        if src in df.columns:
            df[dst] = (pd.to_datetime(df[src], unit="s", utc=True)
                         .dt.tz_convert(NZ_TZ))

    if "arrival_delay_s" in df.columns:
        df["arrival_delay_min"] = (df["arrival_delay_s"] / 60).round(1)
    return df


# ---------------------------------------------------------------------------
# 3. LOOK at the data
# ---------------------------------------------------------------------------
def summarise(df: pd.DataFrame, fmt: str) -> None:
    print(f"\nFormat received:        {fmt}")
    print(f"Rows (trip x stop):     {len(df):,}")
    print(f"Unique trips:           {df['trip_id'].nunique():,}")
    print(f"Unique routes:          {df['route_id'].nunique():,}")

    per_trip = df.groupby("trip_id").size()
    print(f"Stop updates per trip:  min {per_trip.min()}, "
          f"median {per_trip.median():.0f}, max {per_trip.max()}")

    print("\nTrip status counts:")
    print(df.drop_duplicates("trip_id")["trip_relationship"].value_counts().to_string())

    if "arrival_delay_min" in df.columns and df["arrival_delay_min"].notna().any():
        print("\nArrival delay (minutes):")
        print(df["arrival_delay_min"].describe().round(1).to_string())

    print("\nFirst 10 rows:")
    cols = [c for c in ["route_id", "trip_id", "stop_id", "stop_sequence",
                        "arrival_delay_min", "arrival_time_nz"] if c in df.columns]
    print(df[cols].head(10).to_string(index=False))


def main() -> None:
    feed, fmt = fetch_feed()

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(NZ_TZ).strftime("%Y%m%d_%H%M%S")

    # Save the first 5 entities raw BEFORE parsing, so you can always see the
    # original nested shape, even if parsing fails
    json_path = RAW_DIR / f"tripupdates_sample_{stamp}.json"
    sample = {"header": feed.get("header"), "entity": feed.get("entity", [])[:5]}
    json_path.write_text(json.dumps(sample, indent=2))
    print(f"Saved raw sample to {json_path}")

    df = clean(pd.DataFrame(feed_to_rows(feed)))

    if df.empty:
        print("The feed came back empty. Try again during service hours (about 6am to 11pm).")
        return

    summarise(df, fmt)

    csv_path = RAW_DIR / f"tripupdates_{stamp}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\nSaved {csv_path}")


if __name__ == "__main__":
    main()
