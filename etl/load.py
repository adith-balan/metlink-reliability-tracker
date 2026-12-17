"""
Metlink Reliability Tracker - LOAD step

Loads the timetable dimensions and the clean fact files into MySQL (metlink_dw).
Every load is an "upsert" (INSERT ... ON DUPLICATE KEY UPDATE), so running it
twice never creates duplicate rows; it just refreshes them.

Run (from the project root, .venv active):
    python etl/load.py --init            # first time: create database + tables
    python etl/load.py --dims            # load/refresh dimension tables
    python etl/load.py --date 20261125   # load one day's facts
    python etl/load.py --all             # load every clean fact file
    python etl/load.py --init --dims --all   # everything at once
    python etl/load.py --rebuild --dims --all  # drop + recreate metlink_dw, reload all
    python etl/load.py --views           # create/refresh the reporting views

Connection settings come from .env (MYSQL_HOST, MYSQL_PORT, MYSQL_USER,
MYSQL_PASSWORD, MYSQL_DB).
"""

import argparse
import logging
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine

load_dotenv()
NZ_TZ = ZoneInfo("Pacific/Auckland")
GTFS_DIR = Path("data/raw/gtfs/current")
CLEAN_DIR = Path("data/clean")
SCHEMA_SQL = Path("sql/01_create_schema.sql")
VIEWS_SQL = Path("sql/02_create_views.sql")
LOG_DIR = Path("logs")
DB_NAME = os.getenv("MYSQL_DB", "metlink_dw")
CHUNK = 5000

# dim_date covers the whole collection period with room to spare
DATE_FROM, DATE_TO = date(2026, 11, 1), date(2027, 12, 31)

MODES = {2: "Train", 3: "Bus", 4: "Ferry", 5: "Cable car", 712: "School bus"}
# (band name, start minute, end minute, sort order) - weekday-style bands
TIME_BANDS = [("Early", 0, 7 * 60, 1), ("AM peak", 7 * 60, 9 * 60, 2),
              ("Inter-peak", 9 * 60, 15 * 60, 3), ("PM peak", 15 * 60, 18 * 60 + 30, 4),
              ("Evening", 18 * 60 + 30, 24 * 60, 5)]

log = logging.getLogger("load")


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now(NZ_TZ).strftime("%Y%m%d")
    fmt = logging.Formatter("%(asctime)s  %(levelname)-7s  %(message)s", "%Y-%m-%d %H:%M:%S")
    for handler in (logging.FileHandler(LOG_DIR / f"load_{day}.log", encoding="utf-8"),
                    logging.StreamHandler()):
        handler.setFormatter(fmt)
        log.addHandler(handler)
    log.setLevel(logging.INFO)


# ---------------------------------------------------------------------------
# Connection helpers
# ---------------------------------------------------------------------------
def make_engine(with_db: bool = True) -> Engine:
    password = os.getenv("MYSQL_PASSWORD")
    if password is None:
        raise SystemExit("MYSQL_PASSWORD missing from .env (see .env.example)")
    url = URL.create(
        "mysql+pymysql",
        username=os.getenv("MYSQL_USER", "root"),
        password=password,
        host=os.getenv("MYSQL_HOST", "localhost"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        database=DB_NAME if with_db else None,
    )
    return create_engine(url, pool_pre_ping=True)


def upsert(engine: Engine, table: str, df: pd.DataFrame, keys: list[str]) -> int:
    """Insert rows; if the primary key already exists, update the other columns."""
    if df.empty:
        return 0
    df = df.astype(object).where(pd.notna(df), None)   # NaN -> SQL NULL
    cols = list(df.columns)
    updates = [c for c in cols if c not in keys] or keys
    sql = text(
        f"INSERT INTO {table} ({', '.join(cols)}) "
        f"VALUES ({', '.join(':' + c for c in cols)}) "
        f"ON DUPLICATE KEY UPDATE {', '.join(f'{c} = VALUES({c})' for c in updates)}"
    )
    records = df.to_dict("records")
    with engine.begin() as conn:            # one transaction: all rows or none
        for i in range(0, len(records), CHUNK):
            conn.execute(sql, records[i:i + CHUNK])
    return len(records)


def log_run(engine: Engine, step: str, table: str, rows: int, status: str,
            message: str = "", service_date: date | None = None) -> None:
    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO etl_run_log (step, service_date, target_table, rows_loaded, status, message) "
            "VALUES (:step, :sd, :tbl, :rows, :status, :msg)"),
            {"step": step, "sd": service_date, "tbl": table, "rows": rows,
             "status": status, "msg": message[:500]})


# ---------------------------------------------------------------------------
# 1. Create the database and tables
# ---------------------------------------------------------------------------
def drop_database() -> None:
    """Remove metlink_dw completely. Safe here: everything can be reloaded
    from the CSV files in data/clean/ and the timetable."""
    with make_engine(with_db=False).begin() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS {DB_NAME}"))
    log.info("Dropped database %s", DB_NAME)


def run_sql_file(path: Path) -> int:
    """Run every statement in a .sql file (statements end with ';')."""
    statements = [s.strip() for s in path.read_text(encoding="utf-8").split(";")]
    statements = [s for s in statements
                  if s and not all(l.strip().startswith("--") or not l.strip()
                                   for l in s.splitlines())]
    with make_engine(with_db=False).begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))
    return len(statements)


def init_schema() -> None:
    n = run_sql_file(SCHEMA_SQL)
    log.info("Schema ready: database %s and %d statements run", DB_NAME, n)


def create_views() -> None:
    n = run_sql_file(VIEWS_SQL)
    log.info("Views ready: %d statements run from %s", n, VIEWS_SQL)


# ---------------------------------------------------------------------------
# 2. Dimensions
# ---------------------------------------------------------------------------
def build_dim_date() -> pd.DataFrame:
    d = pd.DataFrame({"full_date": pd.date_range(DATE_FROM, DATE_TO, freq="D")})
    out = pd.DataFrame({
        "date_key": d["full_date"].dt.strftime("%Y%m%d").astype(int),
        "full_date": d["full_date"].dt.date,
        "day_name": d["full_date"].dt.day_name(),
        "day_of_week": d["full_date"].dt.day_of_week + 1,
        "week_start_date": (d["full_date"] - pd.to_timedelta(d["full_date"].dt.day_of_week, unit="D")).dt.date,
        "month_number": d["full_date"].dt.month,
        "month_name": d["full_date"].dt.month_name(),
        "year_number": d["full_date"].dt.year,
    })
    out["is_weekend"] = (out["day_of_week"] >= 6).astype(int)
    return out


def build_dim_time() -> pd.DataFrame:
    rows = []
    for minute in range(24 * 60):
        band, order = next((b, o) for b, start, end, o in TIME_BANDS if start <= minute < end)
        rows.append({"time_key": minute, "time_label": f"{minute // 60:02d}:{minute % 60:02d}",
                     "hour_number": minute // 60, "minute_number": minute % 60,
                     "time_band": band, "band_order": order})
    return pd.DataFrame(rows)


def build_dim_route() -> pd.DataFrame:
    r = pd.read_csv(GTFS_DIR / "routes.txt", dtype=str)
    r["route_type"] = pd.to_numeric(r["route_type"], errors="coerce").astype("Int64")
    r["mode"] = r["route_type"].map(MODES).fillna("Other")
    return r[["route_id", "route_short_name", "route_long_name", "route_type",
              "mode", "route_color"]]


def build_dim_stop() -> pd.DataFrame:
    s = pd.read_csv(GTFS_DIR / "stops.txt", dtype=str)
    for col in ("stop_lat", "stop_lon"):
        s[col] = pd.to_numeric(s[col], errors="coerce").round(7)
    return s[["stop_id", "stop_code", "stop_name", "stop_lat", "stop_lon", "zone_id"]]


def build_dim_trip() -> pd.DataFrame:
    t = pd.read_csv(GTFS_DIR / "trips.txt", dtype=str)
    t["direction_id"] = pd.to_numeric(t["direction_id"], errors="coerce").astype("Int64")
    return t[["trip_id", "route_id", "direction_id", "trip_headsign", "service_id"]]


def load_dims(engine: Engine) -> None:
    dims = [("dim_date", build_dim_date(), ["date_key"]),
            ("dim_time", build_dim_time(), ["time_key"]),
            ("dim_route", build_dim_route(), ["route_id"]),
            ("dim_stop", build_dim_stop(), ["stop_id"]),
            ("dim_trip", build_dim_trip(), ["trip_id"])]
    for table, df, keys in dims:
        try:
            rows = upsert(engine, table, df, keys)
        except Exception as err:
            log_run(engine, "load_dims", table, 0, "FAILED", str(err))
            log.exception("  %s FAILED", table)
            raise SystemExit(f"Stopped: {table} failed to load (details above).")
        log_run(engine, "load_dims", table, rows, "OK")
        log.info("  %-10s %8s rows", table, f"{rows:,}")


# ---------------------------------------------------------------------------
# 3. Facts
# ---------------------------------------------------------------------------
def nz_naive(series: pd.Series) -> pd.Series:
    """'2026-11-25 08:32:53+13:00' -> naive NZ local datetime for MySQL DATETIME."""
    return pd.to_datetime(series, utc=True).dt.tz_convert(NZ_TZ).dt.tz_localize(None)


def as_int_flag(series: pd.Series) -> pd.Series:
    return series.astype(str).str.lower().map({"true": 1, "false": 0})


def prepare_stop_events(path: Path) -> pd.DataFrame:
    e = pd.read_csv(path, dtype={"trip_id": str, "route_id": str, "stop_id": str,
                                 "vehicle_id": str})
    e["date_key"] = pd.to_datetime(e["service_date"]).dt.strftime("%Y%m%d").astype(int)
    for col in ("scheduled_arrival_nz", "observed_arrival_nz", "last_poll_nz"):
        e[col] = nz_naive(e[col])
    sched = e["scheduled_arrival_nz"]
    e["scheduled_time_key"] = (sched.dt.hour * 60 + sched.dt.minute).astype("Int64")
    for col in ("is_on_time", "is_early", "is_late", "is_prediction",
                "is_extreme_delay", "in_timetable"):
        e[col] = as_int_flag(e[col])
    e = e.rename(columns={"scheduled_arrival_nz": "scheduled_arrival",
                          "observed_arrival_nz": "observed_arrival",
                          "last_poll_nz": "last_poll"})
    return e[["date_key", "trip_id", "stop_sequence", "route_id", "stop_id",
              "direction_id", "vehicle_id", "scheduled_time_key", "scheduled_arrival",
              "observed_arrival", "delay_s", "delay_min", "is_on_time", "is_early",
              "is_late", "is_prediction", "is_extreme_delay", "in_timetable",
              "readings", "last_poll"]]


def prepare_trips(path: Path) -> pd.DataFrame:
    t = pd.read_csv(path, dtype={"trip_id": str, "route_id": str, "vehicle_id": str,
                                 "start_time": str})
    t["date_key"] = pd.to_datetime(t["service_date"]).dt.strftime("%Y%m%d").astype(int)
    hm = t["start_time"].str.split(":", expand=True).astype(float)
    t["start_time_key"] = ((hm[0] * 60 + hm[1]) % 1440).astype("Int64")   # 25:10 -> 01:10
    t["first_seen"] = nz_naive(t["first_seen_nz"])
    t["last_seen"] = nz_naive(t["last_seen_nz"])
    return t[["date_key", "trip_id", "route_id", "direction_id", "start_time",
              "start_time_key", "vehicle_id", "trip_status", "first_seen", "last_seen",
              "polls_seen", "stops_observed", "avg_delay_min", "max_delay_min",
              "last_delay_min", "on_time_pct"]]


def load_facts_for(engine: Engine, tag: str) -> None:
    service_date = datetime.strptime(tag, "%Y%m%d").date()
    for table, prep, keys in [
        ("fact_stop_event", prepare_stop_events, ["date_key", "trip_id", "stop_sequence"]),
        ("fact_trip", prepare_trips, ["date_key", "trip_id"]),
    ]:
        path = CLEAN_DIR / f"{table}_{tag}.csv"
        if not path.exists():
            log.warning("  %s not found - run etl/transform.py first", path)
            continue
        try:
            rows = upsert(engine, table, prep(path), keys)
            log_run(engine, "load_facts", table, rows, "OK", path.name, service_date)
            log.info("  %s %-16s %8s rows", tag, table, f"{rows:,}")
        except Exception as err:
            log_run(engine, "load_facts", table, 0, "FAILED", str(err), service_date)
            log.exception("  %s %s FAILED", tag, table)


def main() -> None:
    parser = argparse.ArgumentParser(description="Load Metlink data into MySQL")
    parser.add_argument("--init", action="store_true", help="create database and tables")
    parser.add_argument("--rebuild", action="store_true",
                        help="drop metlink_dw and create it again (then reload)")
    parser.add_argument("--dims", action="store_true", help="load dimension tables")
    parser.add_argument("--views", action="store_true", help="create/refresh reporting views")
    parser.add_argument("--date", help="load facts for one service day (YYYYMMDD)")
    parser.add_argument("--all", action="store_true", help="load every clean fact file")
    args = parser.parse_args()
    if not (args.init or args.rebuild or args.dims or args.date or args.all or args.views):
        parser.print_help()
        return
    setup_logging()

    if args.rebuild:
        drop_database()
    if args.init or args.rebuild:
        init_schema()
    if args.views or args.rebuild:
        create_views()
    engine = make_engine()
    if args.dims:
        log.info("Loading dimensions ...")
        load_dims(engine)
    tags = []
    if args.all:
        tags = sorted({p.stem.rsplit("_", 1)[1] for p in CLEAN_DIR.glob("fact_trip_*.csv")})
    elif args.date:
        tags = [args.date]
    if tags:
        log.info("Loading facts for %d day(s) ...", len(tags))
        for tag in tags:
            load_facts_for(engine, tag)
    log.info("Done.")


if __name__ == "__main__":
    main()
