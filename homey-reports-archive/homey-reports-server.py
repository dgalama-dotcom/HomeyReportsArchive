#!/usr/bin/env python3
"""homey-reports-server.py — serves the analysis page (web/index.html) and a
small JSON API on top of it, straight from the SQLite database. Read-only —
this process never writes to the database (only homey-reports-archiver.py
and homey-reports-backfill.py do that).

Deliberately using only the standard library (http.server + sqlite3), no
Flask or other package needed — same minimalist approach as the weight-app
service. Runs via systemd (homey-reports-server.service), on port 8091 by
default (next to weight-app's 8090).
"""

import argparse
import json
import sqlite3
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import homeyreports as hr

WEB_DIR = Path(__file__).with_name("web")

# Columns that may be requested as a timeseries metric — whitelist, since the
# name comes straight from the querystring and is pasted into SQL.
ALLOWED_METRICS = {
    "apps_total", "apps_disabled", "apps_crashed", "apps_updateable",
    "flows_basic_total", "flows_basic_broken", "flows_basic_disabled",
    "flows_advanced_total", "flows_advanced_broken", "flows_advanced_disabled",
    "logicvars_total", "homeyscripts_total", "betterlogic_total",
    "devices_total", "devices_virtual", "devices_ir", "devices_other", "devices_group",
    "zwave_total", "zwave_unreachable", "zwave_unknown",
    "zigbee_total", "zigbee_stale", "low_battery_total",
    "storage_free_bytes", "storage_total_bytes", "memory_free_bytes", "memory_total_bytes",
    "images_total", "moods_total", "alarms_total", "alarms_enabled",
    "users_total", "zones_total", "notifications_total", "uptime_seconds",
}


def _connect(db_path):
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    return con


class Handler(BaseHTTPRequestHandler):
    db_path = None  # set by main()

    def log_message(self, fmt, *args):
        hr.log.info("%s - %s", self.address_string(), fmt % args)

    def _json(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _static(self, filename, content_type):
        path = WEB_DIR / filename
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            self.send_error(404, "Not found")
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            self._static("index.html", "text/html; charset=utf-8")
            return

        if not path.startswith("/api/"):
            self.send_error(404, "Not found")
            return

        con = _connect(self.db_path)
        try:
            if path == "/api/summary":
                self._api_summary(con)
            elif path == "/api/timeseries":
                self._api_timeseries(con, qs)
            elif path == "/api/events":
                self._api_events(con, qs)
            elif path == "/api/apps":
                self._api_apps(con)
            elif path.startswith("/api/apps/"):
                app_id = urllib.parse.unquote(path[len("/api/apps/"):])
                self._api_app_history(con, app_id)
            else:
                self.send_error(404, "Unknown API path")
        except Exception as e:
            hr.log.exception("Error handling %s", path)
            self._json(500, {"error": str(e)})
        finally:
            con.close()

    # -- endpoints -----------------------------------------------------

    def _api_summary(self, con):
        row = con.execute(
            "SELECT * FROM daily_snapshots ORDER BY report_date DESC LIMIT 1"
        ).fetchone()
        first_row = con.execute(
            "SELECT MIN(report_date) AS d FROM daily_snapshots"
        ).fetchone()
        total_days = con.execute("SELECT COUNT(*) AS n FROM daily_snapshots").fetchone()["n"]
        if row is None:
            self._json(200, {"latest": None, "first_date": None, "day_count": 0})
            return
        self._json(200, {
            "latest": dict(row),
            "first_date": first_row["d"],
            "day_count": total_days,
        })

    def _api_timeseries(self, con, qs):
        metric = (qs.get("metric") or [""])[0]
        if metric not in ALLOWED_METRICS:
            self._json(400, {"error": f"Unknown metric: {metric!r}. Allowed: {sorted(ALLOWED_METRICS)}"})
            return
        date_from = (qs.get("from") or [""])[0] or "0000-01-01"
        date_to = (qs.get("to") or [""])[0] or "9999-12-31"
        rows = con.execute(
            f"SELECT report_date, {metric} AS value, source FROM daily_snapshots "
            f"WHERE report_date BETWEEN ? AND ? AND {metric} IS NOT NULL ORDER BY report_date",
            (date_from, date_to),
        ).fetchall()
        self._json(200, {"metric": metric, "points": [dict(r) for r in rows]})

    def _api_events(self, con, qs):
        date_from = (qs.get("from") or [""])[0] or "0000-01-01"
        date_to = (qs.get("to") or [""])[0] or "9999-12-31"
        category = (qs.get("category") or [""])[0]
        search = (qs.get("q") or [""])[0].strip()
        limit = min(int((qs.get("limit") or ["500"])[0]), 2000)

        conditions = ["report_date BETWEEN ? AND ?"]
        params = [date_from, date_to]
        if category:
            conditions.append("category = ?")
            params.append(category)
        if search:
            conditions.append("description LIKE ?")
            params.append(f"%{search}%")
        where = " AND ".join(conditions)
        rows = con.execute(
            f"SELECT report_date, category, event_type, severity, description, details_json, source "
            f"FROM events WHERE {where} ORDER BY report_date DESC, id DESC LIMIT ?",
            params + [limit],
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["names"] = json.loads(d.pop("details_json") or "null")
            result.append(d)
        self._json(200, {"events": result})

    def _api_apps(self, con):
        rows = con.execute(
            """
            SELECT app_id, app_name, version, report_date FROM app_daily ad
            WHERE report_date = (SELECT MAX(report_date) FROM app_daily ad2 WHERE ad2.app_id = ad.app_id)
            ORDER BY app_name COLLATE NOCASE
            """
        ).fetchall()
        self._json(200, {"apps": [dict(r) for r in rows]})

    def _api_app_history(self, con, app_id):
        rows = con.execute(
            "SELECT report_date, version, app_name FROM app_daily WHERE app_id=? ORDER BY report_date",
            (app_id,),
        ).fetchall()
        # Compress down to just the moments where the version actually changed
        history = []
        previous_version = None
        for r in rows:
            if r["version"] != previous_version:
                history.append({"report_date": r["report_date"], "version": r["version"]})
                previous_version = r["version"]
        self._json(200, {
            "app_id": app_id,
            "app_name": rows[-1]["app_name"] if rows else None,
            "history": history,
        })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=hr.CONFIG_PATH)
    args = parser.parse_args()

    hr.setup_logging()
    cfg = hr.Config(args.config)
    hr.open_db(cfg.db_path).close()  # ensures the schema exists, even before the first archiver run

    Handler.db_path = cfg.db_path
    server = ThreadingHTTPServer(("0.0.0.0", cfg.port), Handler)
    hr.log.info("homey-reports-server listening on port %d (database: %s)", cfg.port, cfg.db_path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
