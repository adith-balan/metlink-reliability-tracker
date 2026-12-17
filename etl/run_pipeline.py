"""
Metlink Reliability Tracker - nightly pipeline (orchestrator)

Runs the batch steps in the right order, once a night:
  1. Timetable: if the last download is 7+ days old, run extract_static.py.
     If the timetable changed, reload the dimension tables.
  2. For every finished service day whose clean files are missing or out of
     date (because new snapshots arrived), run transform.py then load.py.
     This also catches up automatically after nights the laptop was off.

The live collector (extract_realtime.py) runs separately every 2 minutes.

Run by hand (from the project root, .venv active):
    python etl/run_pipeline.py
Or nightly at 1am via the "Metlink Nightly" scheduled task
(scripts/setup_nightly.ps1).
"""

import logging
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

NZ_TZ = ZoneInfo("Pacific/Auckland")
STAGING_DIR = Path("data/staging")
CLEAN_DIR = Path("data/clean")
GTFS_DIR = Path("data/raw/gtfs")
HASH_FILE = GTFS_DIR / "current" / "_source_hash.md5"
LOG_DIR = Path("logs")
TIMETABLE_MAX_AGE_DAYS = 7

log = logging.getLogger("pipeline")


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now(NZ_TZ).strftime("%Y%m%d")
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%Y-%m-%d %H:%M:%S")
    handlers = [logging.FileHandler(LOG_DIR / f"pipeline_{day}.log", encoding="utf-8")]
    if sys.stderr is not None:               # no console when run by pythonw
        handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.setFormatter(fmt)
        log.addHandler(handler)
    log.setLevel(logging.INFO)


def run_step(name: str, *args: str) -> bool:
    """Run one ETL script as a separate process and log its result."""
    cmd = [sys.executable, *args]
    log.info("> %s: %s", name, " ".join(args))
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        log.error("  %s FAILED (exit %d)\n%s", name, result.returncode,
                  (result.stderr or result.stdout)[-2000:])
        return False
    log.info("  %s OK", name)
    return True


# ---------------------------------------------------------------------------
# 1. Timetable refresh
# ---------------------------------------------------------------------------
def timetable_is_old() -> bool:
    zips = sorted(GTFS_DIR.glob("gtfs_*.zip"))
    if not zips:
        return True
    age = datetime.now() - datetime.fromtimestamp(zips[-1].stat().st_mtime)
    return age > timedelta(days=TIMETABLE_MAX_AGE_DAYS)


def refresh_timetable() -> None:
    if not timetable_is_old():
        log.info("Timetable is less than %d days old - skipping download",
                 TIMETABLE_MAX_AGE_DAYS)
        return
    before = HASH_FILE.read_text().strip() if HASH_FILE.exists() else None
    if not run_step("extract_static", "etl/extract_static.py"):
        return
    after = HASH_FILE.read_text().strip() if HASH_FILE.exists() else None
    if after != before:
        log.info("Timetable changed - reloading dimension tables")
        run_step("load_dims", "etl/load.py", "--dims")
    else:
        log.info("Timetable unchanged")


# ---------------------------------------------------------------------------
# 2. Which service days need processing?
# ---------------------------------------------------------------------------
def days_to_process() -> list[str]:
    """Finished days (before today) whose clean output is missing or older
    than the staging files it is built from (that day + the next morning)."""
    today = datetime.now(NZ_TZ).strftime("%Y%m%d")
    todo = []
    for staging in sorted(STAGING_DIR.glob("tripupdates_*.csv")):
        tag = staging.stem.split("_")[1]
        if tag >= today:
            continue                         # today is still being collected
        next_day = (datetime.strptime(tag, "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")
        sources = [staging, STAGING_DIR / f"tripupdates_{next_day}.csv"]
        newest_source = max(p.stat().st_mtime for p in sources if p.exists())
        clean = CLEAN_DIR / f"fact_trip_{tag}.csv"
        if not clean.exists() or clean.stat().st_mtime < newest_source:
            todo.append(tag)
    return todo


def main() -> None:
    setup_logging()
    started = datetime.now()
    log.info("===== Nightly pipeline started =====")

    refresh_timetable()

    days = days_to_process()
    if not days:
        log.info("No service days need processing")
    failed = []
    for tag in days:
        ok = (run_step(f"transform {tag}", "etl/transform.py", "--date", tag)
              and run_step(f"load {tag}", "etl/load.py", "--date", tag))
        if not ok:
            failed.append(tag)

    seconds = (datetime.now() - started).total_seconds()
    log.info("===== Finished in %.0f s: %d day(s) processed, %d failed %s =====",
             seconds, len(days) - len(failed), len(failed), failed or "")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
