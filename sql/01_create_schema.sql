-- ============================================================================
-- Metlink Reliability Tracker - star schema (MySQL 8)
--
-- Grain of the main fact table: one trip, at one stop, on one service day.
-- Times are stored as New Zealand local time (Pacific/Auckland).
--
-- Run automatically with:  python etl/load.py --init
-- (or open this file in MySQL Workbench and run it)
-- ============================================================================

CREATE DATABASE IF NOT EXISTS metlink_dw
    CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE metlink_dw;

-- ---------------------------------------------------------------- dimensions
CREATE TABLE IF NOT EXISTS dim_date (
    date_key           INT          NOT NULL PRIMARY KEY,   -- e.g. 20261125
    full_date          DATE         NOT NULL,
    day_name           VARCHAR(9)   NOT NULL,               -- Monday ...
    day_of_week        TINYINT      NOT NULL,               -- 1 = Monday ... 7 = Sunday
    is_weekend         TINYINT(1)   NOT NULL,
    is_public_holiday  TINYINT(1)   NOT NULL DEFAULT 0,
    week_start_date    DATE         NOT NULL,               -- Monday of that week
    month_number       TINYINT      NOT NULL,
    month_name         VARCHAR(9)   NOT NULL,
    year_number        SMALLINT     NOT NULL
);

CREATE TABLE IF NOT EXISTS dim_time (
    time_key      SMALLINT     NOT NULL PRIMARY KEY,   -- minute of the day, 0 to 1439
    time_label    CHAR(5)      NOT NULL,               -- '08:30'
    hour_number   TINYINT      NOT NULL,
    minute_number TINYINT      NOT NULL,
    time_band     VARCHAR(12)  NOT NULL,               -- AM peak, Inter-peak ...
    band_order    TINYINT      NOT NULL                -- to sort bands in Power BI
);

CREATE TABLE IF NOT EXISTS dim_route (
    route_id          VARCHAR(20)   NOT NULL PRIMARY KEY,
    route_short_name  VARCHAR(20),                     -- what riders see: 110, KPL
    route_long_name   VARCHAR(150),
    route_type        SMALLINT,
    mode              VARCHAR(20),                     -- Bus, Train, Ferry ...
    route_color       CHAR(6)
);

CREATE TABLE IF NOT EXISTS dim_stop (
    stop_id     VARCHAR(20)    NOT NULL PRIMARY KEY,
    stop_code   VARCHAR(20),
    stop_name   VARCHAR(150),
    stop_lat    DECIMAL(10,7),
    stop_lon    DECIMAL(10,7),
    zone_id     VARCHAR(10)
);

CREATE TABLE IF NOT EXISTS dim_trip (
    trip_id        VARCHAR(100)   NOT NULL PRIMARY KEY,
    route_id       VARCHAR(20),
    direction_id   TINYINT,
    trip_headsign  VARCHAR(150),
    service_id     VARCHAR(100),
    INDEX ix_trip_route (route_id)
);

-- --------------------------------------------------------------------- facts
CREATE TABLE IF NOT EXISTS fact_stop_event (
    date_key            INT           NOT NULL,
    trip_id             VARCHAR(100)   NOT NULL,
    stop_sequence       SMALLINT      NOT NULL,
    route_id            VARCHAR(20)   NOT NULL,
    stop_id             VARCHAR(20)   NOT NULL,
    direction_id        TINYINT,
    vehicle_id          VARCHAR(20),
    scheduled_time_key  SMALLINT,                      -- joins to dim_time
    scheduled_arrival   DATETIME,
    observed_arrival    DATETIME,
    delay_s             INT,
    delay_min           DECIMAL(7,2),
    is_on_time          TINYINT(1),
    is_early            TINYINT(1),
    is_late             TINYINT(1),
    is_prediction       TINYINT(1),
    is_extreme_delay    TINYINT(1),
    in_timetable        TINYINT(1),
    readings            SMALLINT,
    last_poll           DATETIME,
    loaded_at           TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP
                                      ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (date_key, trip_id, stop_sequence),   -- makes reloads safe
    INDEX ix_event_route (route_id, date_key),
    INDEX ix_event_stop (stop_id),
    INDEX ix_event_time (scheduled_time_key)
);

CREATE TABLE IF NOT EXISTS fact_trip (
    date_key        INT           NOT NULL,
    trip_id         VARCHAR(100)   NOT NULL,
    route_id        VARCHAR(20)   NOT NULL,
    direction_id    TINYINT,
    start_time      CHAR(8),
    start_time_key  SMALLINT,
    vehicle_id      VARCHAR(20),
    trip_status     VARCHAR(20),                       -- Scheduled, Cancelled ...
    first_seen      DATETIME,
    last_seen       DATETIME,
    polls_seen      SMALLINT,
    stops_observed  SMALLINT,
    avg_delay_min   DECIMAL(7,2),
    max_delay_min   DECIMAL(7,2),
    last_delay_min  DECIMAL(7,2),
    on_time_pct     DECIMAL(5,1),
    loaded_at       TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP
                                  ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (date_key, trip_id),
    INDEX ix_trip_route_date (route_id, date_key)
);

-- ------------------------------------------------------------- pipeline log
CREATE TABLE IF NOT EXISTS etl_run_log (
    run_id        INT           NOT NULL AUTO_INCREMENT PRIMARY KEY,
    run_at        TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    step          VARCHAR(30)   NOT NULL,              -- load_dims, load_facts
    service_date  DATE,
    target_table  VARCHAR(40),
    rows_loaded   INT,
    status        VARCHAR(10)   NOT NULL,              -- OK / FAILED
    message       VARCHAR(500)
);
