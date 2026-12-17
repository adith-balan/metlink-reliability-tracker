-- ============================================================================
-- Metlink Reliability Tracker - reporting views (MySQL 8)
--
-- Views are saved queries. Power BI and Excel read these instead of the raw
-- tables, so the joins and business rules live in one place.
--
-- Create or refresh them with:  python etl/load.py --views
-- ============================================================================

USE metlink_dw;

-- ----------------------------------------------------------------------------
-- 1. vw_stop_event: every stop event with readable names (main Power BI table)
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_stop_event AS
SELECT
    f.date_key,
    d.full_date,
    d.day_name,
    d.day_of_week,
    d.is_weekend,
    d.week_start_date,
    f.trip_id,
    t.trip_headsign,
    f.direction_id,
    f.route_id,
    r.route_short_name,
    r.route_long_name,
    r.mode,
    f.stop_id,
    s.stop_name,
    s.stop_lat,
    s.stop_lon,
    f.stop_sequence,
    f.scheduled_time_key,
    tm.time_label        AS scheduled_time,
    tm.hour_number       AS scheduled_hour,
    tm.time_band,
    tm.band_order,
    f.scheduled_arrival,
    f.observed_arrival,
    f.delay_s,
    f.delay_min,
    f.is_on_time,
    f.is_early,
    f.is_late,
    f.is_extreme_delay
FROM fact_stop_event f
LEFT JOIN dim_date  d  ON d.date_key  = f.date_key
LEFT JOIN dim_route r  ON r.route_id  = f.route_id
LEFT JOIN dim_stop  s  ON s.stop_id   = f.stop_id
LEFT JOIN dim_trip  t  ON t.trip_id   = f.trip_id
LEFT JOIN dim_time  tm ON tm.time_key = f.scheduled_time_key;

-- ----------------------------------------------------------------------------
-- 2. vw_trip: one row per trip with names (cancellations, trip-level delay)
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_trip AS
SELECT
    ft.date_key,
    d.full_date,
    d.day_name,
    d.is_weekend,
    ft.trip_id,
    t.trip_headsign,
    ft.route_id,
    r.route_short_name,
    r.mode,
    ft.start_time,
    tm.time_band         AS start_time_band,
    ft.trip_status,
    CASE WHEN ft.trip_status = 'Cancelled' THEN 1 ELSE 0 END AS is_cancelled,
    ft.stops_observed,
    ft.avg_delay_min,
    ft.max_delay_min,
    ft.last_delay_min,
    ft.on_time_pct
FROM fact_trip ft
LEFT JOIN dim_date  d  ON d.date_key  = ft.date_key
LEFT JOIN dim_route r  ON r.route_id  = ft.route_id
LEFT JOIN dim_trip  t  ON t.trip_id   = ft.trip_id
LEFT JOIN dim_time  tm ON tm.time_key = ft.start_time_key;

-- ----------------------------------------------------------------------------
-- 3. vw_route_daily: reliability per route per day (trends, Excel summary)
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_route_daily AS
SELECT
    f.date_key,
    d.full_date,
    d.day_name,
    r.route_short_name,
    r.mode,
    COUNT(*)                                  AS stop_events,
    COUNT(DISTINCT f.trip_id)                 AS trips_observed,
    ROUND(AVG(f.is_on_time) * 100, 1)         AS on_time_pct,
    ROUND(AVG(f.is_early)   * 100, 1)         AS early_pct,
    ROUND(AVG(f.is_late)    * 100, 1)         AS late_pct,
    ROUND(AVG(f.delay_min), 2)                AS avg_delay_min,
    ROUND(MAX(f.delay_min), 1)                AS max_delay_min
FROM fact_stop_event f
JOIN dim_date  d ON d.date_key = f.date_key
JOIN dim_route r ON r.route_id = f.route_id
GROUP BY f.date_key, d.full_date, d.day_name, r.route_short_name, r.mode;

-- ----------------------------------------------------------------------------
-- 4. vw_hourly_pattern: reliability by weekday x hour (heatmap page)
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_hourly_pattern AS
SELECT
    r.mode,
    d.day_of_week,
    d.day_name,
    tm.hour_number                            AS scheduled_hour,
    tm.time_band,
    tm.band_order,
    COUNT(*)                                  AS stop_events,
    ROUND(AVG(f.is_on_time) * 100, 1)         AS on_time_pct,
    ROUND(AVG(f.is_early)   * 100, 1)         AS early_pct,
    ROUND(AVG(f.is_late)    * 100, 1)         AS late_pct,
    ROUND(AVG(f.delay_min), 2)                AS avg_delay_min
FROM fact_stop_event f
JOIN dim_date  d  ON d.date_key  = f.date_key
JOIN dim_route r  ON r.route_id  = f.route_id
JOIN dim_time  tm ON tm.time_key = f.scheduled_time_key
GROUP BY r.mode, d.day_of_week, d.day_name, tm.hour_number, tm.time_band, tm.band_order;

-- ----------------------------------------------------------------------------
-- 5. vw_stop_performance: reliability per stop with location (map page)
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_stop_performance AS
SELECT
    s.stop_id,
    s.stop_name,
    s.stop_lat,
    s.stop_lon,
    COUNT(*)                                  AS stop_events,
    COUNT(DISTINCT f.route_id)                AS routes_served,
    ROUND(AVG(f.is_on_time) * 100, 1)         AS on_time_pct,
    ROUND(AVG(f.is_late)    * 100, 1)         AS late_pct,
    ROUND(AVG(f.delay_min), 2)                AS avg_delay_min
FROM fact_stop_event f
JOIN dim_stop s ON s.stop_id = f.stop_id
GROUP BY s.stop_id, s.stop_name, s.stop_lat, s.stop_lon;

-- ----------------------------------------------------------------------------
-- 6. vw_data_coverage: how complete each day's collection is (honesty page)
--    Expected: one poll every 2 minutes from 05:30 to 00:30 = 570 polls.
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW vw_data_coverage AS
SELECT
    f.date_key,
    d.full_date,
    d.day_name,
    COUNT(DISTINCT f.last_poll)               AS polls_with_data,
    570                                       AS polls_expected,
    ROUND(COUNT(DISTINCT f.last_poll) / 570 * 100, 1) AS coverage_pct,
    COUNT(DISTINCT HOUR(f.last_poll))         AS hours_with_data,
    MIN(f.last_poll)                          AS first_poll,
    MAX(f.last_poll)                          AS last_poll,
    COUNT(*)                                  AS stop_events,
    COUNT(DISTINCT f.trip_id)                 AS trips_observed
FROM fact_stop_event f
JOIN dim_date d ON d.date_key = f.date_key
GROUP BY f.date_key, d.full_date, d.day_name;
