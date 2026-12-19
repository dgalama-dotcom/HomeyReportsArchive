"""homeyreports — shared code for homey-reports-archiver.py, homey-reports-backfill.py
and homey-reports-server.py.

Part of the "Homey Reports Archive" project: an archive + analysis page on top
of the daily "Homey Overview" email (the separate HomeyScript script
`homey-overview`, see https://github.com/dgalama-dotcom/HomeyOverview).

Where this service comes from: if you already run `homey-overview` daily,
at some point you'll want a web page where every report is archived and you
can run analyses on it (e.g. "how many flows were added between x and y",
"when did app X update to version Y"). This is a new, standalone service on
the Pi (no InfluxDB/Grafana needed) — just SQLite + Python + a systemd
service that serves a simple web page.

Two data sources:
  - "live": from the moment this service is installed, homey-reports-archiver.py
    reads the Logic variable "Overview_previous_snapshot" straight from
    Homey's local API every day (the same snapshot the HomeyScript script
    itself uses to build the email) and computes the differences with the
    previous day itself — the same approach as the script, rebuilt in Python
    (see diff_snapshots() below).
  - "backfill" (optional): if you've kept older "Homey Overview" emails from
    before you installed this service, you can parse them yourself into the
    same JSONL format as data/homey-overview-backfill.example.jsonl and load
    them via homey-reports-backfill.py. Such an email no longer gives a full
    snapshot — only what was in the email itself, specifically the
    ready-made "Summary & Actions" lines. Those lines are loaded directly as
    events; they're not as structured as the live period (no fixed category,
    no stable IDs), so they're placed in a category on a best-effort basis
    from the text (classify_bullet_category() below). Note: per-app version
    numbers are never present in a backfilled report (that didn't exist
    before `homey-overview` v1.8.0) — "when did app X update to version Y"
    can therefore only be answered from the day you install this service
    onward, never for the period before that.
"""

import configparser
import datetime as dt
import json
import logging
import sqlite3
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

CONFIG_PATH = "/etc/homey-reports/config.ini"
# Fall back to the Homey credentials of the already-existing homey-influx
# service if [homey] is left empty in CONFIG_PATH — so the API key doesn't
# need to be filled in twice anywhere (see config.ini.example).
HOMEY_INFLUX_CONFIG_PATH = "/etc/homey-influx/config.ini"
SCHEMA_PATH = Path(__file__).with_name("schema.sql")
TZ = ZoneInfo("Europe/Amsterdam")
SNAPSHOT_VARIABLE_NAME = "Overview_previous_snapshot"

log = logging.getLogger("homey-reports")


def setup_logging(level="INFO"):
    logging.basicConfig(level=level, format="%(levelname)s %(message)s", stream=sys.stdout)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
class Config:
    def __init__(self, path=CONFIG_PATH):
        cp = configparser.ConfigParser(interpolation=None)
        read_files = cp.read(path, encoding="utf-8")
        if not read_files:
            sys.exit(f"Config not found or not readable: {path}")
        self.path = path

        r = cp["reports"] if cp.has_section("reports") else {}
        self.db_path = r.get("db_path", "/var/lib/homey-reports/reports.db")
        self.port = int(r.get("port", 8091))

        homey_url = ""
        homey_key = ""
        if cp.has_section("homey"):
            homey_url = cp["homey"].get("url", "").strip()
            homey_key = cp["homey"].get("api_key", "").strip()

        if not homey_url or not homey_key:
            # Fall back to homey-influx's config — same Homey, no new
            # authentication needed (see the project note in the docstring above).
            cp2 = configparser.ConfigParser(interpolation=None)
            if cp2.read(HOMEY_INFLUX_CONFIG_PATH, encoding="utf-8") and cp2.has_section("homey"):
                homey_url = homey_url or cp2["homey"].get("url", "").strip()
                homey_key = homey_key or cp2["homey"].get("api_key", "").strip()
                log.info("Homey URL/API key taken from %s", HOMEY_INFLUX_CONFIG_PATH)

        homey_url = homey_url.rstrip("/")
        if homey_url and "://" not in homey_url:
            # Avoids a cryptic requests.exceptions.MissingSchema if the
            # scheme (http://) was accidentally left out of the config.
            log.warning("[homey] url is missing 'http://' (found: %r) — added automatically.", homey_url)
            homey_url = "http://" + homey_url
        self.homey_url = homey_url
        self.homey_key = homey_key

        if not self.homey_url or not self.homey_key:
            log.warning(
                "No Homey URL/API key found (not in %s, and not in %s either). "
                "homey-reports-archiver.py cannot run without one.",
                path, HOMEY_INFLUX_CONFIG_PATH,
            )


# ---------------------------------------------------------------------------
# Homey (local Web API, same pattern as homeyinflux.Homey)
# ---------------------------------------------------------------------------
class Homey:
    def __init__(self, cfg):
        self.url = cfg.homey_url
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {cfg.homey_key}"

    def _get(self, path, params=None, timeout=15):
        r = self.s.get(f"{self.url}{path}", params=params, timeout=timeout)
        if r.status_code in (401, 403):
            raise PermissionError(
                f"Homey rejected the API key ({r.status_code}). Is the key correct and "
                "does it have read access to Logic variables?"
            )
        r.raise_for_status()
        return r.json()

    def logic_variables(self):
        """All Logic variables, {id: {id, name, type, value, ...}}."""
        return self._get("/api/manager/logic/variable/")

    def logic_variable_value(self, name):
        """The (string) value of the Logic variable with this name, or None if it
        doesn't exist or is empty."""
        data = self.logic_variables()
        items = data.values() if isinstance(data, dict) else data
        for v in items:
            if isinstance(v, dict) and v.get("name") == name:
                return v.get("value") or None
        return None

    def previous_snapshot(self):
        """Fetches and parses the Overview_previous_snapshot variable. Returns None if
        it doesn't exist (yet) or is empty."""
        raw = self.logic_variable_value(SNAPSHOT_VARIABLE_NAME)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError) as e:
            raise RuntimeError(f"Could not parse {SNAPSHOT_VARIABLE_NAME} as JSON: {e}")


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
def open_db(db_path):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return con


def _getdate_local(iso_ts):
    """ISO timestamp (with or without 'Z') -> date string 'YYYY-MM-DD' in Europe/Amsterdam."""
    s = iso_ts.replace("Z", "+00:00")
    d = dt.datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(TZ).date().isoformat()


def _bool_to_int(w):
    return None if w is None else (1 if w else 0)


# Columns of daily_snapshots that come straight from a live Homey snapshot
# dict under the same name (snapshot key == column name), as far as the
# names happen to match. The rest is mapped explicitly in snapshot_to_row()
# below (the snapshot uses camelCase, the table snake_case, and a few names
# differ further still).
def snapshot_to_row(snapshot):
    """Converts a live Overview_previous_snapshot dict (as the HomeyScript script
    stores it) into a row for daily_snapshots. Returns (report_date, dict)."""
    s = snapshot
    report_date = _getdate_local(s["ts"]) if s.get("ts") else dt.datetime.now(TZ).date().isoformat()
    row = {
        "report_date": report_date,
        "source": "live",
        "captured_at": dt.datetime.now(TZ).isoformat(),
        "homey_version": s.get("homeyVersion"),
        "homey_name": s.get("homeyName"),
        "homey_model": None,  # not stored in the live snapshot (it is present in the email itself)
        "uptime_seconds": s.get("uptimeSeconds"),
        "wifi_connected": _bool_to_int(s.get("wifi")),
        "ethernet_connected": _bool_to_int(s.get("ethernet")),
        "update_available": None,  # same — not in the snapshot, only in the email
        "users_total": s.get("usersTotal"),
        "zones_total": s.get("zonesTotal"),
        "notifications_total": s.get("notificationsTotal"),
        "apps_total": s.get("appsTotal"),
        "apps_disabled": s.get("appsDisabled"),
        "apps_crashed": s.get("appsCrashed"),
        "apps_updateable": None,
        "flows_basic_total": s.get("flowsTotal"),
        "flows_basic_broken": s.get("flowsBroken"),
        "flows_basic_disabled": s.get("flowsDisabled"),
        "flows_advanced_total": s.get("advFlowsTotal"),
        "flows_advanced_broken": s.get("advFlowsBroken"),
        "flows_advanced_disabled": s.get("advFlowsDisabled"),
        "logicvars_total": s.get("logicVarsTotal"),
        "homeyscripts_total": s.get("homeyscriptScripts"),
        "betterlogic_total": s.get("betterLogicTotal"),
        "devices_total": s.get("devicesTotal"),
        "devices_virtual": s.get("virtualDevices"),
        "devices_ir": s.get("irDevices"),
        "devices_other": s.get("otherDevices"),
        "devices_group": None,
        "zwave_total": s.get("zwaveTotal"),
        "zwave_unreachable": s.get("zwaveUnreachable"),
        "zwave_unknown": s.get("zwaveUnknown"),
        "zigbee_total": s.get("zigbeeTotal"),
        "zigbee_stale": s.get("zigbeeStale"),
        "low_battery_total": s.get("lowBatteryTotal"),
        "storage_total_bytes": None,
        "storage_free_bytes": None,
        "memory_total_bytes": None,
        "memory_free_bytes": None,
        "images_total": s.get("imagesTotal"),
        "moods_total": s.get("moodsTotal"),
        "alarms_total": s.get("alarmsTotal"),
        "alarms_enabled": s.get("alarmsEnabled"),
        "raw_json": json.dumps(s, ensure_ascii=False),
    }
    return report_date, row


def upsert_daily_snapshot(con, row):
    columns = list(row.keys())
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{k}=excluded.{k}" for k in columns if k != "report_date")
    con.execute(
        f"INSERT INTO daily_snapshots ({', '.join(columns)}) VALUES ({placeholders}) "
        f"ON CONFLICT(report_date) DO UPDATE SET {updates}",
        [row[k] for k in columns],
    )


def latest_snapshot_before(con, report_date):
    """The most recent live snapshot before report_date (regardless of whether it's
    exactly 'yesterday' — same behaviour as the script itself: diff against whatever
    was last saved, whether or not a day was skipped). Returns (report_date,
    raw_json dict) or (None, None)."""
    row = con.execute(
        "SELECT report_date, raw_json FROM daily_snapshots "
        "WHERE source='live' AND report_date < ? ORDER BY report_date DESC LIMIT 1",
        (report_date,),
    ).fetchone()
    if not row:
        return None, None
    return row["report_date"], json.loads(row["raw_json"])


def insert_event(con, report_date, category, event_type, severity, description, names=None, source="live"):
    con.execute(
        "INSERT INTO events (report_date, category, event_type, severity, description, details_json, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (report_date, category, event_type, severity, description,
         json.dumps(names, ensure_ascii=False) if names is not None else None, source),
    )


def delete_live_events_for(con, report_date):
    """Makes a repeated run for the same day idempotent: first discard the events
    the archiver previously computed for that day, then insert them again."""
    con.execute("DELETE FROM events WHERE report_date=? AND source='live'", (report_date,))


# ---------------------------------------------------------------------------
# Diff logic for the live period — Python equivalent of the diffLines() /
# diffByIdWithRename() / diffIdSubset() helpers in the HomeyScript script
# itself. Deliberately a lighter version: for the analysis page, "what
# changed and when" matters more than every edge-case nuance of the email
# (e.g. exactly distinguishing "removed" from "recovered" for a Z-Wave/Zigbee
# node that's no longer in the current set is simply labelled "reachable
# again / reporting again" here, even in the rare case that the node has
# since been unpaired — cosmetic, not a double count).
# ---------------------------------------------------------------------------
def _set_diff(prev_names, curr_names):
    prev = set(prev_names or [])
    curr = set(curr_names or [])
    return sorted(curr - prev), sorted(prev - curr)


def _id_diff_with_rename(prev_by_id, curr_by_id):
    prev_by_id = prev_by_id or {}
    curr_by_id = curr_by_id or {}
    added = [curr_by_id[i] for i in curr_by_id if i not in prev_by_id]
    removed = [prev_by_id[i] for i in prev_by_id if i not in curr_by_id]
    renamed = [(prev_by_id[i], curr_by_id[i]) for i in curr_by_id if i in prev_by_id and prev_by_id[i] != curr_by_id[i]]
    return sorted(added), sorted(removed), renamed


def _id_subset_diff(prev_ids, curr_ids):
    prev = set(prev_ids or [])
    curr = set(curr_ids or [])
    return sorted(curr - prev), sorted(prev - curr)


def diff_snapshots(report_date, prev, curr):
    """Returns a list of event dicts (category, event_type, severity, description,
    names) for the difference between the previous (prev) and current (curr) live
    snapshot. prev may be None (first run — only the current system-status
    problems are reported then, no diffs)."""
    events = []

    def add(category, event_type, severity, description, names=None):
        events.append({"category": category, "event_type": event_type, "severity": severity,
                        "description": description, "names": names})

    if prev is None:
        if curr.get("wifi") is False:
            add("system", "disconnected", "crit", "WiFi is currently not connected.")
        if curr.get("ethernet") is False:
            add("system", "disconnected", "crit", "Ethernet is currently not connected.")
        return events

    # System: transitions
    if prev.get("wifi") is not False and curr.get("wifi") is False:
        add("system", "disconnected", "crit", "WiFi disconnected since the previous scan.")
    elif prev.get("wifi") is False and curr.get("wifi") is True:
        add("system", "recovered", "info", "WiFi connected again.")
    if prev.get("ethernet") is not False and curr.get("ethernet") is False:
        add("system", "disconnected", "crit", "Ethernet disconnected since the previous scan.")
    elif prev.get("ethernet") is False and curr.get("ethernet") is True:
        add("system", "recovered", "info", "Ethernet connected again.")
    if prev.get("throttledCurrent") is not True and curr.get("throttledCurrent") is True:
        add("system", "throttled", "crit", "Throttling detected since the previous scan.")
    if prev.get("undervoltageCurrent") is not True and curr.get("undervoltageCurrent") is True:
        add("system", "undervoltage", "crit", "Under-voltage detected since the previous scan.")
    if prev.get("homeyVersion") and curr.get("homeyVersion") and prev["homeyVersion"] != curr["homeyVersion"]:
        add("system", "firmware_updated", "info",
            f"Homey firmware updated: {prev['homeyVersion']} → {curr['homeyVersion']}.")
    if (prev.get("uptimeSeconds") is not None and curr.get("uptimeSeconds") is not None
            and curr["uptimeSeconds"] < prev["uptimeSeconds"] and prev.get("homeyVersion") == curr.get("homeyVersion")):
        add("system", "restarted", "warn", "Homey restarted unexpectedly since the previous scan (no firmware update).")
    if prev.get("homeyName") and curr.get("homeyName") and prev["homeyName"] != curr["homeyName"]:
        add("system", "renamed", "info", f"Homey renamed: {prev['homeyName']} → {curr['homeyName']}.")

    # Users
    added, removed = _set_diff(prev.get("userNames"), curr.get("userNames"))
    if added:
        add("users", "added", "crit", f"{len(added)} user(s) added — check whether this was expected.", added)
    if removed:
        add("users", "removed", "info", f"{len(removed)} user(s) removed.", removed)

    # Apps: installed/uninstalled (name-based, same as the script itself)
    added, removed = _set_diff(prev.get("appsAllNames"), curr.get("appsAllNames"))
    if added:
        add("apps", "added", "info", f"{len(added)} app(s) installed.", added)
    if removed:
        add("apps", "removed", "info", f"{len(removed)} app(s) removed.", removed)
    # Disabled/crashed subset (recovered = back in the population but no longer disabled/crashed)
    still_exist = set(curr.get("appsAllNames") or [])
    added, removed = _set_diff(prev.get("appsDisabledNames"), curr.get("appsDisabledNames"))
    if added:
        add("apps", "disabled", "warn", f"{len(added)} app(s) disabled.", added)
    recovered = [n for n in removed if n in still_exist]
    if recovered:
        add("apps", "enabled", "info", f"{len(recovered)} app(s) enabled again.", recovered)
    added, removed = _set_diff(prev.get("appsCrashedNames"), curr.get("appsCrashedNames"))
    if added:
        add("apps", "crashed", "crit", f"{len(added)} app(s) crashed.", added)
    recovered = [n for n in removed if n in still_exist]
    if recovered:
        add("apps", "recovered", "info", f"{len(recovered)} app(s) no longer crashed.", recovered)

    # App versions (new since script v1.8.0 — only diffable once the PREVIOUS
    # snapshot also had appVersionsById)
    prev_versions = prev.get("appVersionsById") or {}
    curr_versions = curr.get("appVersionsById") or {}
    if prev_versions and curr_versions:
        for app_id, info in curr_versions.items():
            previous = prev_versions.get(app_id)
            if previous and previous.get("version") and info.get("version") and previous["version"] != info["version"]:
                add("app_version", "version_changed", "info",
                    f"{info.get('name', app_id)} updated: {previous['version']} → {info['version']}.",
                    [info.get("name", app_id), previous["version"], info["version"]])

    # App settings changed / paused (new since script v2.1.0/v2.1.1). The
    # script itself already computes and persists a per-app "churn streak"
    # counter (appSettingsChurnStreak) into each day's snapshot: it increments
    # by 1 on any day that app's settings fingerprint differs from the
    # previous day, and resets to 0 on a quiet (unchanged) day. We don't need
    # to re-derive this from the raw fingerprints ourselves — comparing
    # yesterday's and today's already-computed streak value is enough to
    # classify what happened, and stays in lockstep with the script's own
    # logic by construction (same source data, same persisted counter).
    # Only reachable once curr actually has this field (script v2.1.0+); on
    # an older script version this whole block is a no-op.
    prev_streaks = prev.get("appSettingsChurnStreak") or {}
    curr_streaks = curr.get("appSettingsChurnStreak") or {}
    if curr_streaks:
        names_by_id = curr.get("appVersionsById") or {}
        changed_apps, paused_apps = [], []
        for app_id, curr_streak in curr_streaks.items():
            previous_streak = prev_streaks.get(app_id, 0)
            if curr_streak <= previous_streak:
                continue  # unchanged this run, or the streak was just reset — nothing to report
            name = (names_by_id.get(app_id) or {}).get("name", app_id)
            if curr_streak == 1:
                changed_apps.append(name)
            elif curr_streak == 2:
                paused_apps.append(name)
            # curr_streak >= 3: already recognized as "noisy", stays silent
        if changed_apps:
            add("app_settings", "changed", "info",
                f"{len(changed_apps)} app(s) had a settings change.", sorted(changed_apps))
        if paused_apps:
            add("app_settings", "paused", "info",
                f"{len(paused_apps)} app(s) recognized as noisy — further settings changes "
                "will be silenced until a quiet run.", sorted(paused_apps))

    # Flows (basic + advanced): created/deleted/renamed via the id maps, broken/disabled via the id subsets
    for label, prefix in (("Basic flows", ""), ("Advanced flows", "adv")):
        cat = "flows_basic" if prefix == "" else "flows_advanced"
        all_key = f"{prefix}FlowsAllById" if prefix else "flowsAllById"
        broken_key = f"{prefix}FlowsBrokenIds" if prefix else "flowsBrokenIds"
        disabled_key = f"{prefix}FlowsDisabledIds" if prefix else "flowsDisabledIds"
        added, removed, renamed = _id_diff_with_rename(prev.get(all_key), curr.get(all_key))
        if added:
            add(cat, "added", "info", f"{len(added)} {label.lower()} created.", added)
        if removed:
            add(cat, "removed", "info", f"{len(removed)} {label.lower()} deleted.", removed)
        for old_name, new_name in renamed:
            add(cat, "renamed", "info", f"{label} renamed: {old_name} → {new_name}.", [old_name, new_name])
        exists = set((curr.get(all_key) or {}).keys())
        names_by_id = curr.get(all_key) or {}
        added, removed = _id_subset_diff(prev.get(broken_key), curr.get(broken_key))
        if added:
            add(cat, "broken", "crit", f"{len(added)} {label.lower()} broken.", [names_by_id.get(i, i) for i in added])
        fixed = [i for i in removed if i in exists]
        if fixed:
            add(cat, "fixed", "info", f"{len(fixed)} {label.lower()} fixed (no longer broken).", [names_by_id.get(i, i) for i in fixed])
        added, removed = _id_subset_diff(prev.get(disabled_key), curr.get(disabled_key))
        if added:
            add(cat, "disabled", "info", f"{len(added)} {label.lower()} disabled.", [names_by_id.get(i, i) for i in added])
        reenabled = [i for i in removed if i in exists]
        if reenabled:
            add(cat, "enabled", "info", f"{len(reenabled)} {label.lower()} enabled again.", [names_by_id.get(i, i) for i in reenabled])

    # Virtual / Other devices: added/removed/renamed via id map
    for cat, key in (("devices_virtual", "virtualDeviceById"), ("devices_other", "otherDeviceById")):
        added, removed, renamed = _id_diff_with_rename(prev.get(key), curr.get(key))
        if added:
            add(cat, "added", "info", f"{len(added)} device(s) added ({cat}).", added)
        if removed:
            add(cat, "removed", "info", f"{len(removed)} device(s) removed ({cat}).", removed)
        for old_name, new_name in renamed:
            add(cat, "renamed", "info", f"Device renamed: {old_name} → {new_name}.", [old_name, new_name])

    # Z-Wave
    added, removed, renamed = _id_diff_with_rename(prev.get("zwaveDeviceById"), curr.get("zwaveDeviceById"))
    if added:
        add("zwave", "added", "info", f"{len(added)} Z-Wave device(s) added.", added)
    if removed:
        add("zwave", "removed", "info", f"{len(removed)} Z-Wave device(s) removed.", removed)
    for old_name, new_name in renamed:
        add("zwave", "renamed", "info", f"Z-Wave device renamed: {old_name} → {new_name}.", [old_name, new_name])
    added, removed = _id_subset_diff(prev.get("zwaveUnreachableIds"), curr.get("zwaveUnreachableIds"))
    if added:
        add("zwave", "unreachable", "warn", f"{len(added)} Z-Wave node(s) no longer reachable.", [str(i) for i in added])
    if removed:
        add("zwave", "recovered", "info", f"{len(removed)} Z-Wave node(s) reachable again.", [str(i) for i in removed])

    # Zigbee
    added, removed, renamed = _id_diff_with_rename(prev.get("zigbeeNodeById"), curr.get("zigbeeNodeById"))
    if added:
        add("zigbee", "added", "info", f"{len(added)} Zigbee node(s) added.", added)
    if removed:
        add("zigbee", "removed", "info", f"{len(removed)} Zigbee node(s) removed.", removed)
    for old_name, new_name in renamed:
        add("zigbee", "renamed", "info", f"Zigbee node renamed: {old_name} → {new_name}.", [old_name, new_name])
    added, removed = _id_subset_diff(prev.get("zigbeeStaleIds"), curr.get("zigbeeStaleIds"))
    if added:
        add("zigbee", "not_responding", "warn", f"{len(added)} Zigbee node(s) no longer responding.", [str(i) for i in added])
    if removed:
        add("zigbee", "recovered", "info", f"{len(removed)} Zigbee node(s) reporting again.", [str(i) for i in removed])

    # Low battery (name-based, same as the script)
    added, removed = _set_diff(prev.get("lowBatteryDeviceNames"), curr.get("lowBatteryDeviceNames"))
    if added:
        add("devices_other", "low_battery", "warn", f"{len(added)} device(s) with low battery.", added)
    if removed:
        add("devices_other", "battery_ok", "info", f"{len(removed)} device(s) no longer low on battery.", removed)

    # Logic & scripts, zones, moods — name-based count/membership diffs
    for cat, key, label in (
        ("logic", "logicVarNames", "Logic variable(s)"),
        ("logic", "homeyscriptScriptNames", "HomeyScript script(s)"),
        ("logic", "betterLogicNames", "Better Logic variable(s)"),
        ("zones", "zoneNames", "zone(s)"),
        ("moods", "moodNames", "mood(s)"),
    ):
        added, removed = _set_diff(prev.get(key), curr.get(key))
        if added:
            add(cat, "added", "info", f"{len(added)} {label} added.", added)
        if removed:
            add(cat, "removed", "info", f"{len(removed)} {label} removed.", removed)

    return events


# ---------------------------------------------------------------------------
# Category recognition for the backfilled Summary lines (free text, English,
# from the email itself — see homey-reports-backfill.py). Best effort, not
# guaranteed 100% correct; purely so the analysis page can filter on it
# roughly. Order matters: more specific terms first.
# ---------------------------------------------------------------------------
_CATEGORY_KEYWORDS = [
    ("app_version", ("app version",)),
    ("apps", ("app ", "apps ", "📦")),
    ("flows_advanced", ("advanced flow",)),
    ("flows_basic", ("basic flow", "🔀")),
    ("zwave", ("z-wave", "zwave", "📡")),
    ("zigbee", ("zigbee", "📶")),
    ("devices_virtual", ("virtual device",)),
    ("devices_other", ("other device", "low battery", "🔋")),
    ("logic", ("logic variable", "homeyscript", "better logic", "🧠")),
    ("zones", ("zone", "📍")),
    ("moods", ("mood", "🎭")),
    ("users", ("user", "👤")),
    ("system", ("wifi", "ethernet", "throttl", "voltage", "firmware", "restart", "renamed: ", "backup", "🏠", "🔄")),
]


def classify_bullet_category(text):
    t = (text or "").lower()
    for category, keywords in _CATEGORY_KEYWORDS:
        if any(k in t for k in keywords):
            return category
    return "other"
