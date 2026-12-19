#!/usr/bin/env python3
"""homey-reports-archiver.py — daily: fetch the Homey Overview snapshot and save
it + the differences with the previous day into the SQLite database.

Runs via the systemd timer homey-reports-archiver.timer, by default every day
at 08:10 local time (10 minutes after the "Homey Overview - scheduled mail"
flow, so that day's snapshot is already in place). Running it again for the
same day is safe: the row in daily_snapshots and the live events for that day
are overwritten, not duplicated.

Manual testing (e.g. before enabling the timer for the first time):
    sudo -u pi python3 /opt/homey-reports/homey-reports-archiver.py --test
--test fetches the snapshot and displays it, without writing anything to the
database.

Recompute all live events once (e.g. after a change to diff_snapshots() in
homeyreports.py — the live events already stored in the database keep
whatever the old logic produced until this runs):
    sudo -u pi python3 /opt/homey-reports/homey-reports-archiver.py --recompute-all
For every already-stored live day, reads the saved raw_json snapshot again
and rebuilds the corresponding events (idempotent, same delete+insert
pattern as the normal daily run). Writes nothing to daily_snapshots itself,
only to events. Doesn't fetch anything from Homey, so it also works without
network access.
"""

import argparse
import json
import sys

import homeyreports as hr


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true",
                         help="Fetch the snapshot and display it, write nothing.")
    parser.add_argument("--recompute-all", action="store_true",
                         help="Recompute the live events for every already-stored live day "
                              "(reads raw_json back, doesn't fetch anything from Homey).")
    parser.add_argument("--config", default=hr.CONFIG_PATH)
    args = parser.parse_args()

    hr.setup_logging()
    log = hr.log

    if args.recompute_all:
        cfg = hr.Config(args.config)
        con = hr.open_db(cfg.db_path)
        try:
            rows = con.execute(
                "SELECT report_date, raw_json FROM daily_snapshots WHERE source='live' ORDER BY report_date"
            ).fetchall()
            total_events = 0
            for row in rows:
                report_date = row["report_date"]
                curr_snapshot = json.loads(row["raw_json"])
                _, prev_snapshot = hr.latest_snapshot_before(con, report_date)
                hr.delete_live_events_for(con, report_date)
                events = hr.diff_snapshots(report_date, prev_snapshot, curr_snapshot)
                for ev in events:
                    hr.insert_event(con, report_date, ev["category"], ev["event_type"], ev["severity"],
                                     ev["description"], ev["names"], source="live")
                total_events += len(events)
            con.commit()
        finally:
            con.close()
        log.info("Recomputed events for %d live day(s), %d event(s) in total.",
                  len(rows), total_events)
        return

    cfg = hr.Config(args.config)
    if not cfg.homey_url or not cfg.homey_key:
        sys.exit("No Homey URL/API key available — see the warning log above.")

    homey = hr.Homey(cfg)
    try:
        snapshot = homey.previous_snapshot()
    except PermissionError as e:
        sys.exit(str(e))

    if snapshot is None:
        sys.exit(
            "Overview_previous_snapshot is empty or doesn't exist. Has the Homey Overview "
            "script (homey-overview) run at least once today?"
        )

    report_date, row = hr.snapshot_to_row(snapshot)

    if args.test:
        print(f"Snapshot date: {report_date}")
        print(f"Homey: {row['homey_name']} (v{row['homey_version']})")
        print(f"Apps: {row['apps_total']}  Flows (basic/advanced): "
              f"{row['flows_basic_total']}/{row['flows_advanced_total']}  "
              f"Devices: {row['devices_total']}  Z-Wave: {row['zwave_total']}  "
              f"Zigbee: {row['zigbee_total']}")
        app_versions = (snapshot.get("appVersionsById") or {})
        print(f"App versions recorded for {len(app_versions)} app(s) "
              f"(empty = script not on v1.8.0+ yet, or first run).")
        print("(--test: nothing written to the database.)")
        return

    con = hr.open_db(cfg.db_path)
    try:
        prev_date, prev_snapshot = hr.latest_snapshot_before(con, report_date)
        hr.upsert_daily_snapshot(con, row)

        # Per-app versions per day (for the version-history query on the web page)
        con.execute("DELETE FROM app_daily WHERE report_date=?", (report_date,))
        for app_id, info in (snapshot.get("appVersionsById") or {}).items():
            con.execute(
                "INSERT INTO app_daily (report_date, app_id, app_name, version) VALUES (?, ?, ?, ?)",
                (report_date, app_id, info.get("name"), info.get("version")),
            )

        # Events: always recomputed for this day (idempotent on a repeated run)
        hr.delete_live_events_for(con, report_date)
        events = hr.diff_snapshots(report_date, prev_snapshot, snapshot)
        for ev in events:
            hr.insert_event(con, report_date, ev["category"], ev["event_type"], ev["severity"],
                             ev["description"], ev["names"], source="live")

        con.commit()
    finally:
        con.close()

    if prev_date is None:
        log.info("First live snapshot saved for %s (no previous day to compare against).", report_date)
    else:
        log.info("Snapshot %s saved (compared with %s): %d event(s) found.",
                  report_date, prev_date, len(events))


if __name__ == "__main__":
    main()
