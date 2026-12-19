-- schema.sql — tables for homey-reports (report archive + analysis)
-- Created automatically (CREATE TABLE IF NOT EXISTS) by each of the scripts
-- on first use; this file is purely documentation/reference and is also
-- shipped on its own so the schema can be seen at a glance.

-- One row per day for which a Homey Overview report is known, whether it
-- comes from the live daily snapshot (from the install date onward) or was
-- backfilled from Gmail (24 August through 1 November 2026).
-- The columns below are a flat, easy-to-query subset; the full original
-- record (the Homey snapshot, or the parsed email record) is kept unchanged
-- in raw_json, for anything not separately broken out here.
CREATE TABLE IF NOT EXISTS daily_snapshots (
    report_date          TEXT PRIMARY KEY,   -- 'YYYY-MM-DD', Europe/Amsterdam
    source                TEXT NOT NULL,      -- 'live' | 'backfill'
    captured_at           TEXT,               -- ISO timestamp when this row was recorded
    homey_version         TEXT,
    homey_name            TEXT,
    homey_model           TEXT,
    uptime_seconds         INTEGER,
    wifi_connected         INTEGER,            -- 0/1, NULL = unknown
    ethernet_connected     INTEGER,
    update_available       TEXT,
    users_total            INTEGER,
    zones_total            INTEGER,
    notifications_total    INTEGER,
    apps_total INTEGER, apps_disabled INTEGER, apps_crashed INTEGER, apps_updateable INTEGER,
    flows_basic_total INTEGER, flows_basic_broken INTEGER, flows_basic_disabled INTEGER,
    flows_advanced_total INTEGER, flows_advanced_broken INTEGER, flows_advanced_disabled INTEGER,
    logicvars_total INTEGER, homeyscripts_total INTEGER, betterlogic_total INTEGER,
    devices_total INTEGER, devices_virtual INTEGER, devices_ir INTEGER, devices_other INTEGER, devices_group INTEGER,
    zwave_total INTEGER, zwave_unreachable INTEGER, zwave_unknown INTEGER,
    zigbee_total INTEGER, zigbee_stale INTEGER,
    low_battery_total       INTEGER,
    storage_total_bytes     INTEGER,
    storage_free_bytes      INTEGER,
    memory_total_bytes      INTEGER,
    memory_free_bytes       INTEGER,
    images_total            INTEGER,
    moods_total              INTEGER,
    alarms_total              INTEGER,
    alarms_enabled            INTEGER,
    raw_json                  TEXT NOT NULL    -- full snapshot (live) or email record (backfill)
);

-- One row per (day, app) for each day the app version is known.
-- Only available from v1.8.0 of the Homey Overview script onward (1 November
-- 2026) — the 77 retrieved Gmail reports never recorded this, so there is
-- structurally no data in this table for the period before that.
CREATE TABLE IF NOT EXISTS app_daily (
    report_date  TEXT NOT NULL,
    app_id        TEXT NOT NULL,
    app_name      TEXT,
    version        TEXT,
    PRIMARY KEY (report_date, app_id)
);
CREATE INDEX IF NOT EXISTS idx_app_daily_app ON app_daily(app_id, report_date);

-- One row per detected change/notice — either computed ourselves (live
-- period, by comparing two consecutive snapshots, just like the script
-- itself does for the email), or taken from the already ready-made
-- "Summary & Actions" lines of a retrieved Gmail report (backfill period,
-- where full per-category name lists are no longer available to diff
-- ourselves).
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    report_date   TEXT NOT NULL,
    category      TEXT NOT NULL,   -- apps | flows_basic | flows_advanced | devices_virtual |
                                    -- devices_other | zwave | zigbee | logic | zones | moods |
                                    -- users | app_version | app_settings | system | other
    event_type    TEXT NOT NULL,   -- added | removed | renamed | disabled | enabled | broken |
                                    -- fixed | crashed | recovered | version_changed | changed |
                                    -- paused | delta | note
    severity      TEXT NOT NULL,   -- crit | warn | info
    description   TEXT NOT NULL,   -- human-readable text, as shown on the analysis page
    details_json  TEXT,            -- names / old->new value / etc. (JSON, optional)
    source         TEXT NOT NULL    -- live | backfill
);
CREATE INDEX IF NOT EXISTS idx_events_date ON events(report_date);
CREATE INDEX IF NOT EXISTS idx_events_category ON events(category);
