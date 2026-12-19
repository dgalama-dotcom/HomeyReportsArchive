# Homey Reports Archive v1.0.0 — history & trends for Homey Overview

A small, self-hosted companion service for the
[Homey Overview](https://github.com/dgalama-dotcom/HomeyOverview) HomeyScript.
Homey Overview emails you a daily system report; this service archives every
day's report in a local SQLite database and serves a small analysis page on
top of it, so you can answer questions like "how many flows did I add between
date X and Y" or "when did app X update to version Y", instead of digging
through old emails.

![...](screenshot.png)


## What you need

- A Raspberry Pi (or any always-on Linux box) with Python 3 and SQLite —
  no extra packages, this uses only the Python standard library
  (`http.server`, `sqlite3`).
- [Homey Overview](https://github.com/dgalama-dotcom/HomeyOverview) **v1.8.0
  or later**, already running daily on your Homey. This service reads the
  Logic variable `Overview_previous_snapshot` that script maintains — without
  it, there's nothing for this service to archive.
- A Homey API key with at least "View devices" and "View zones" permissions
  (Homey web app → Settings → API keys), *unless* you already run another
  service on the same Pi that talks to Homey (e.g. your own Homey-to-InfluxDB
  bridge) with Homey credentials already saved in `/etc/homey-influx/config.ini`
  — this service can reuse those instead of needing its own.

## What it does

- **Daily archiving.** A systemd timer runs 10 minutes after your scheduled
  Homey Overview email (08:10 by default), reads the current snapshot
  straight from Homey's local API, and computes what changed since the
  previous day — the same diff logic the HomeyScript itself uses to build
  its "Summary & Actions" section, reimplemented in Python.
- **Analysis page.** Status tiles for right now, a line chart of any tracked
  count over a chosen period (30 days / 90 days / 1 year / all time), a
  searchable/filterable list of every recorded event, and a per-app version
  history (see "Known limitations" below for what that can and can't show).
  Events cover everything the email's "Summary & Actions" section does,
  including app settings changes and the "app settings check paused" notice
  (Homey Overview v2.1.0+) — the archiver reads the script's own per-app
  "churn streak" counter directly, so it stays in step with the script's
  own noisy-app detection rather than re-implementing it separately.
- **Optional backfill.** If you've kept older Homey Overview emails from
  before you installed this service, you can parse them yourself into the
  same JSONL format (see `data/homey-overview-backfill.example.jsonl` for the
  exact shape) and load them with `homey-reports-backfill.py`. This only
  recovers the plain-text "Summary & Actions" lines from each email, not a
  full snapshot — no per-app version numbers, for instance, since Homey
  Overview didn't record those before its own v1.8.0.

## Installing

Run the following **on the Raspberry Pi itself** (e.g. over SSH) — not on
your own computer.

Get the code onto the Pi, either by cloning this repo:

```bash
git clone https://github.com/dgalama-dotcom/HomeyReportsArchive.git
cd HomeyReportsArchive
```

or by downloading it as a ZIP (GitHub's green **Code → Download ZIP**
button) and unzipping it there instead:

```bash
unzip HomeyReportsArchive-main.zip
cd HomeyReportsArchive-main
```

Then, from inside that folder, install:

```bash
sudo bash install.sh
```

The installer copies the code to `/opt/homey-reports`, creates
`/etc/homey-reports/config.ini` from the example if it doesn't exist yet,
sets up the database directory, installs the systemd units, tests the
connection to Homey, and — if that test passes — enables and starts the
server and the daily timer. If the Homey connection test fails, it tells you
to fill in `/etc/homey-reports/config.ini` and run the installer again.

Re-running the installer is safe: it updates the code and systemd units but
leaves your config and database alone — handy for picking up a later update
(`git pull` first, then `sudo bash install.sh` again).

Once it's running, open `http://<your-pi's-ip-address>:8091` in a browser
(port 8091 by default — changeable in `/etc/homey-reports/config.ini`
before installing, or after by editing it and restarting
`homey-reports-server.service`).

## Notes / known limitations

- **No authentication on the analysis page or its API.** Anyone who can
  reach the chosen port on your network can see it. Don't port-forward this
  to the internet without putting something (a reverse proxy with auth, a
  VPN) in front of it yourself.
- **App version history only starts from whenever you install this
  service** (or from the start of your own backfill data, if you load any).
  "When did app X update to version Y" can't be answered for anything
  earlier than that.
- **The Python diff logic is a simplified rebuild** of the HomeyScript's own
  diff helpers, not a shared codebase — in particular, Z-Wave/Zigbee
  "reachable again" detection can, in a rare case, misreport a device that
  was actually removed as "reachable again" instead of omitting it.
  Cosmetic only; it doesn't affect counts.
- **Backfilled events are categorized by matching text**, not by a stable
  ID or field — not guaranteed to be 100% correct for older, free-text
  summary lines.
- If your Homey Overview flow ever runs twice on the same calendar day,
  only the later email's data is kept for that day when backfilling.

## License / sharing

Same as Homey Overview: feel free to modify, extend, and re-share this.
