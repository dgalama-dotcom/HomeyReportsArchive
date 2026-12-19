# Changelog

All notable changes to Homey Reports Archive are documented here.

## v1.0.0 (2026-11-04, first public release)

### Added
- Daily archiving of the Homey Overview snapshot (`Overview_previous_snapshot`)
  into a local SQLite database, via a systemd timer 10 minutes after the
  scheduled Homey Overview email.
- A Python rebuild of the HomeyScript's diff logic (`diff_snapshots()`),
  recording the same kinds of events the email's "Summary & Actions" section
  shows (apps installed/updated, flows broken/disabled, device reachability,
  etc.) into a searchable/filterable `events` table.
- An analysis web page (`homey-reports-server.py` + `web/index.html`):
  current-state tiles, a line chart of any tracked count over a chosen
  period, a searchable event list, and a per-app version history (tracked
  from installation onward).
- Optional backfill loader (`homey-reports-backfill.py`) for older Homey
  Overview emails you've parsed yourself into the documented JSONL format —
  see `data/homey-overview-backfill.example.jsonl`.
- Reuses an existing Homey API key from `/etc/homey-influx/config.ini` if
  present, so you don't need a second one if you already run a similar
  service on the same Pi.
- Tracks Homey Overview's "App settings changed" / "App settings check
  paused" findings (script v2.1.0/v2.1.1) as events, by reading the script's
  own persisted per-app churn-streak counter directly — no separate
  reimplementation of the noisy-app detection, so it can't drift out of
  sync with the script's own logic. Requires nothing extra to install;
  on an older script version (pre-v2.1.0) this is simply a no-op.

### Known limitations
See "Notes / known limitations" in README.md.
