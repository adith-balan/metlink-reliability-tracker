"""
Metlink Reliability Tracker - EXTRACT step (static timetable)

Downloads Metlink's GTFS static timetable (a zip of text files: routes, stops,
trips, stop_times, calendar ...), keeps a dated copy, and unzips the latest
version into data/raw/gtfs/current/ for the transform step to use.

Run it about once a week (Metlink updates the timetable regularly):
    python etl/extract_static.py

Note: by downloading this file you agree to Metlink's GTFS Terms of Use:
https://www.metlink.org.nz/general-transit-feed-specification
"""

import hashlib
import shutil
import zipfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

URL = "https://static.opendata.metlink.org.nz/v1/gtfs/full.zip"
NZ_TZ = ZoneInfo("Pacific/Auckland")
GTFS_DIR = Path("data/raw/gtfs")
CURRENT_DIR = GTFS_DIR / "current"


def file_hash(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def main() -> None:
    GTFS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(NZ_TZ).strftime("%Y%m%d")
    zip_path = GTFS_DIR / f"gtfs_{stamp}.zip"

    print(f"Downloading {URL} ...")
    response = requests.get(URL, timeout=120)
    response.raise_for_status()
    zip_path.write_bytes(response.content)
    print(f"Saved {zip_path} ({len(response.content) / 1_048_576:.1f} MB)")

    # Skip unzipping if this timetable is identical to the one we already have
    marker = CURRENT_DIR / "_source_hash.txt"
    new_hash = file_hash(zip_path)
    if marker.exists() and marker.read_text().strip() == new_hash:
        print("Timetable unchanged since last download. Nothing else to do.")
        return

    if CURRENT_DIR.exists():
        shutil.rmtree(CURRENT_DIR)
    CURRENT_DIR.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(CURRENT_DIR)
    marker.write_text(new_hash)

    # Quick look at what we got
    print(f"\nUnzipped to {CURRENT_DIR}:")
    for txt in sorted(CURRENT_DIR.glob("*.txt")):
        rows = sum(1 for _ in txt.open(encoding="utf-8-sig")) - 1
        print(f"  {txt.name:<22} {rows:>10,} rows")

    feed_info = CURRENT_DIR / "feed_info.txt"
    if feed_info.exists():
        info = pd.read_csv(feed_info, dtype=str).iloc[0]
        print(f"\nTimetable valid from {info.get('feed_start_date')} "
              f"to {info.get('feed_end_date')} (version {info.get('feed_version')})")


if __name__ == "__main__":
    main()
