# Metlink Reliability Tracker

**How on time is Wellington's public transport, and where and when does it go wrong?**

An end-to-end data project that collects live arrival data from Metlink (Wellington's public transport network), cleans it with a Python ETL pipeline, stores it in a MySQL star schema, and presents it in a five-page Power BI report.

![Network Overview](docs/01_network_overview.png)

---

## The business question

Metlink publishes timetables, but riders care about whether the bus actually turns up on time. This project measures real punctuality across the network and answers four questions:

1. **How reliable is the network overall?** Buses vs trains, day by day.
2. **Which routes run late, and which run early?** Running early is a problem too, because riders miss buses that leave before the timetable.
3. **When do delays happen?** By hour of day, day of week and time band.
4. **Where do delays build up?** Which stops and corridors are worst.

## Key findings

*Collection period: 24 Nov – 17 Dec 2026 (18 days with data, about 444,000 stop events, school buses excluded).*

| Finding | Detail |
|---|---|
| **About 71% of arrivals are on time** | 12.9% early, 16.1% late, average delay 2.1 minutes |
| **Trains are far more reliable than buses** | Trains 90.9% on time vs buses 69.9% |
| **The Wairarapa line (WRL) is the least reliable route** | 39.6% on time, 59.1% late |
| **Lateness peaks in the early afternoon, not the morning rush** | Worst hour is 1–2 PM (23.1% late). AM peak 9.8% late vs inter-peak 19.0% and PM peak 18.8% |
| **Delays accumulate through the day** | Buses climb from about 7% late at 7am to over 20% from midday. Trains have a smaller commuter-peak bump around 6pm |
| **The Hutt Valley corridor has the worst stops** | Most of the 15 latest-running stops are on Taita Drive and Fergusson Drive, where more than half of arrivals are late |
| **Some routes run early, not late** | Routes such as 56 and 58 have 30%+ early arrivals, which needs a different fix (timetable padding) from late-running routes |

## Architecture

```
Metlink Open Data API                        Metlink GTFS timetable
(GTFS-Realtime trip updates)                 (static zip, weekly check)
        │  every 2 min, 5:30am–12:30am                │
        ▼                                             ▼
extract_realtime.py ──► data/staging/*.csv    extract_static.py ──► data/raw/gtfs/
        │                                             │
        └───────────────┬─────────────────────────────┘
                        ▼   nightly at 1am (run_pipeline.py)
                  transform.py  ──►  data/clean/*.csv  (+ quality report)
                        ▼
                    load.py     ──►  MySQL  metlink_dw  (star schema + views)
                        ▼
                  Power BI (ODBC)  ──►  5-page report
```

**Automation:** two Windows Task Scheduler jobs. *Metlink Extract* polls the API every 2 minutes. *Metlink Nightly* runs the full pipeline at 1am, catches up on any missed days, and refreshes the timetable when it changes.

## Tech stack

| Layer | Tools |
|---|---|
| Extract | Python, `requests`, `gtfs-realtime-bindings`, Metlink Open Data API |
| Transform | `pandas` (deduplication, stale-reading filter, timetable joins, delay calculation) |
| Load | MySQL 8, `SQLAlchemy` + `pymysql`, upserts (`ON DUPLICATE KEY UPDATE`) |
| Model | Star schema: 5 dimensions, 2 fact tables, 6 reporting views |
| Report | Power BI Desktop, DAX measures, custom theme, ODBC connection |
| Automation | Windows Task Scheduler, PowerShell |

## Data model

**Facts**
- `fact_stop_event`: one row per bus or train arriving at a stop (scheduled vs observed time, delay, on-time/early/late flags)
- `fact_trip`: one row per trip (observed or cancelled)

**Dimensions:** `dim_date` · `dim_time` (hour, time band) · `dim_route` (mode, name) · `dim_stop` (name, latitude/longitude) · `dim_trip`

**Views:** `vw_stop_event`, `vw_trip`, `vw_route_daily`, `vw_hourly_pattern`, `vw_stop_performance`, `vw_data_coverage`

**Audit:** `etl_run_log` records every pipeline run.

## Definitions

| Term | Meaning |
|---|---|
| On time | Arrived between 1 minute early and 5 minutes late |
| Early | More than 1 minute early |
| Late | More than 5 minutes late |
| Avg delay | Average minutes late (negative = early) |
| Stop event | One bus or train arriving at one stop |

## Data quality rules

- **School buses excluded**: they run on a different timetable and would distort the averages.
- **Deduplicated**: the feed repeats the same arrival in many polls, so only the latest reading per stop per trip is kept.
- **Stale readings dropped**: anything more than 10 minutes older than its poll time.
- **Minimum sample sizes**: a percentage is only shown if it is based on at least 300 stop events (routes, hours) or 100 (stops). Blank or grey in the report means "not enough data", not "no problem".
- **Validated**: the calculated delay (observed − scheduled) was cross-checked against the API's own delay field and matched 100%.

## Limitations

- **Collection gaps:** the collector ran on a laptop, so data is missing when it was asleep or off. 18 of 24 days have data, and even the best days captured about 75% of polls. Early mornings and weekends are thin, and Sunday has too little data to show.
- **Partial view of each trip:** the feed reports one upcoming stop per trip per poll, so not every stop on every trip is observed.
- **Short period:** a few weeks of the school-term timetable, not a full year. Seasonal patterns aren't covered.

The report's **About the Data** page shows these limitations, including a daily coverage chart.

## Report pages

| Page | Question | Screenshot |
|---|---|---|
| Network Overview | How reliable is the network overall? | [view](docs/01_network_overview.png) |
| Route Performance | Which routes run late, and which run early? | [view](docs/02_route_performance.png) |
| Time Patterns | When do delays happen? | [view](docs/03_time_patterns.png) |
| Stop Map | Where do delays build up? | [view](docs/04_stop_map.png) |
| About the Data | Where do the numbers come from, and how far can I trust them? | [view](docs/05_about_the_data.png) |

<p>
  <img src="docs/02_route_performance.png" width="49%">
  <img src="docs/03_time_patterns.png" width="49%">
  <img src="docs/04_stop_map.png" width="49%">
  <img src="docs/05_about_the_data.png" width="49%">
</p>

## Project structure

```
metlink-reliability-tracker/
├── etl/
│   ├── extract_realtime.py   # polls the live API, writes staging CSVs
│   ├── extract_static.py     # downloads the GTFS timetable (skips if unchanged)
│   ├── transform.py          # cleans, deduplicates, joins, calculates delays
│   ├── load.py               # creates the schema, upserts into MySQL
│   └── run_pipeline.py       # nightly orchestrator, catches up on missed days
├── sql/
│   ├── 01_create_schema.sql  # star schema
│   └── 02_create_views.sql   # reporting views
├── scripts/                  # Task Scheduler setup and a status check (PowerShell)
├── explore/                  # first API call and timetable join experiments
├── powerbi/                  # .pbix report, theme and icons
├── docs/                     # report screenshots
├── requirements.txt
└── .env.example              # copy to .env and add your own keys
```

## How to run it

**Prerequisites:** Python 3.11+, MySQL 8, Power BI Desktop, MySQL ODBC driver, and a free [Metlink Open Data API key](https://opendata.metlink.org.nz/).

```powershell
# 1. Set up the environment
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env          # then add your API key and MySQL password

# 2. Create the database and load the timetable
python etl/extract_static.py
python etl/load.py --init
python etl/load.py --dims
python etl/load.py --views

# 3. Collect live data (or schedule it with scripts/setup_scheduler.ps1)
python etl/extract_realtime.py --once

# 4. Process and load (or schedule it with scripts/setup_nightly.ps1)
python etl/run_pipeline.py

# 5. Check that everything is running
.\scripts\check_status.ps1
```

Then open `powerbi/metlink-reliability-tracker.pbix`, point the ODBC data source (`metlink_dw`) at your MySQL server, and click **Refresh**.

> The collected data (`data/`) and logs aren't in this repository: they're large and regenerate from the API. API keys and passwords live only in `.env`, which is excluded by `.gitignore`.

## What I'd do next

- Run the collector on an always-on machine or in the cloud to remove the coverage gaps.
- Collect a full year to compare school terms, holidays and seasons.
- Add weather and roadworks data to explain *why* certain corridors run late.
- Publish the report to Power BI Service with scheduled refresh.

## About

Built by **Adith Balan** as a portfolio project while moving into data analytics.
[LinkedIn](https://www.linkedin.com/in/adith-balan) · [GitHub](https://github.com/adith-balan)

Data: [Metlink Open Data](https://opendata.metlink.org.nz/), used under the Metlink open data licence.
