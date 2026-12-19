#!/usr/bin/env python3
"""homey-reports-backfill.py — one-off: load historical Homey Overview reports
you've parsed yourself into the database.

Run this once, after installation and before (or after, it doesn't matter)
the first live run of homey-reports-archiver.py:

    sudo -u pi python3 /opt/homey-reports/homey-reports-backfill.py

Idempotent: running it again overwrites the same days from the source file,
no duplicates. Never touches days with source='live', even if there is an
overlapping date.

This is optional: without a source file you only miss history from before
this service was installed, the live archiving works independently of it.
You build the source file yourself (default data/homey-overview-backfill.jsonl),
one JSON record per line, one per archived "Homey Overview" email — see
data/homey-overview-backfill.example.jsonl for the exact format, and the
docstring in homeyreports.py for what is and isn't in it (specifically: NO
per-app version numbers from before `homey-overview` v1.8.0).
"""

import argparse
import json
import sys
from pathlib import Path

import homeyreports as hr

DEFAULT_SOURCE_FILE = Path(__file__).with_name("data") / "homey-overview-backfill.jsonl"


def record_to_row(record):
    def b(w):
        return None if w is None else (1 if w else 0)

    return {
        "report_date": record["report_date"],
        "source": "backfill",
        "captured_at": record.get("email_date_utc"),
        "homey_version": record.get("script_version"),
        "homey_name": record.get("homey_name"),
        "homey_model": record.get("homey_model"),
        "uptime_seconds": record.get("uptime_seconds"),
        "wifi_connected": b(record.get("wifi_connected")),
        "ethernet_connected": b(record.get("ethernet_connected")),
        "update_available": record.get("update_available"),
        "users_total": record.get("users_total"),
        "zones_total": record.get("zones_total"),
        "notifications_total": record.get("notifications_total"),
        "apps_total": record.get("apps_total"),
        "apps_disabled": record.get("apps_disabled"),
        "apps_crashed": record.get("apps_crashed"),
        "apps_updateable": record.get("apps_updateable"),
        "flows_basic_total": record.get("flows_basic_total"),
        "flows_basic_broken": record.get("flows_basic_broken"),
        "flows_basic_disabled": record.get("flows_basic_disabled"),
        "flows_advanced_total": record.get("flows_advanced_total"),
        "flows_advanced_broken": record.get("flows_advanced_broken"),
        "flows_advanced_disabled": record.get("flows_advanced_disabled"),
        "logicvars_total": record.get("logicvars_total"),
        "homeyscripts_total": record.get("homeyscripts_total"),
        "betterlogic_total": record.get("betterlogic_total"),
        "devices_total": record.get("devices_total"),
        "devices_virtual": record.get("devices_virtual"),
        "devices_ir": record.get("devices_ir"),
        "devices_other": record.get("devices_other"),
        "devices_group": record.get("devices_group"),
        "zwave_total": record.get("zwave_total"),
        "zwave_unreachable": record.get("zwave_unreachable"),
        "zwave_unknown": record.get("zwave_unknown_nodes"),
        "zigbee_total": record.get("zigbee_total"),
        "zigbee_stale": record.get("zigbee_stale"),
        "low_battery_total": record.get("low_battery_total"),
        "storage_total_bytes": record.get("storage_total_bytes"),
        "storage_free_bytes": record.get("storage_free_bytes"),
        "memory_total_bytes": record.get("memory_total_bytes"),
        "memory_free_bytes": record.get("memory_free_bytes"),
        "images_total": record.get("images_total"),
        "moods_total": record.get("moods_total"),
        "alarms_total": record.get("alarms_total"),
        "alarms_enabled": record.get("alarms_enabled"),
        "raw_json": json.dumps(record, ensure_ascii=False),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_file", nargs="?", default=str(DEFAULT_SOURCE_FILE))
    parser.add_argument("--config", default=hr.CONFIG_PATH)
    args = parser.parse_args()

    hr.setup_logging()
    log = hr.log

    path = Path(args.source_file)
    if not path.exists():
        sys.exit(f"Source file not found: {path}")

    cfg = hr.Config(args.config)
    con = hr.open_db(cfg.db_path)

    day_count = 0
    event_count = 0
    try:
        with path.open(encoding="utf-8") as f:
            for line_number, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                record = json.loads(line)
                report_date = record["report_date"]

                row = record_to_row(record)
                hr.upsert_daily_snapshot(con, row)
                day_count += 1

                # Replace earlier backfill events for this day (idempotent); live
                # events for the same date (could in theory overlap with the
                # very first live day) are left untouched.
                con.execute("DELETE FROM events WHERE report_date=? AND source='backfill'", (report_date,))
                for bullet in record.get("summary_bullets") or []:
                    text = bullet.get("text", "").strip()
                    if not text:
                        continue
                    category = hr.classify_bullet_category(text)
                    severity = bullet.get("severity") or "info"
                    hr.insert_event(con, report_date, category, "summary", severity, text,
                                     bullet.get("names"), source="backfill")
                    event_count += 1
        con.commit()
    finally:
        con.close()

    log.info("Backfill complete: %d day(s) loaded from %s, %d event(s) from the Summary lines.",
              day_count, path, event_count)
    log.info("Note: per-app versions are not recorded in any of these historical reports — "
              "the app version history on the web page only starts from your install date.")


if __name__ == "__main__":
    main()
