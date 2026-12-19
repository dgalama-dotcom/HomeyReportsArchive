#!/bin/bash
# install.sh — installs or updates Homey Reports Archive. Run with: sudo bash install.sh
#
# Requires that you already run the "Homey Overview" HomeyScript script daily
# (https://github.com/dgalama-dotcom/HomeyOverview, v1.8.0 or later) — this
# service reads the Logic variable "Overview_previous_snapshot" that script
# updates every day. Without that script this service has nothing to read.
#
# Running it again is fine: code, systemd units and web files are updated,
# the config (/etc/homey-reports/config.ini) and the database
# (/var/lib/homey-reports/reports.db) are left in place.

set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" -eq 0 ] || { echo "Run this with sudo." >&2; exit 1; }

OPT=/opt/homey-reports
ETC=/etc/homey-reports
VAR=/var/lib/homey-reports
ok()   { echo "   OK  $*"; }
miss() { echo "   !!  $*"; }

echo "== Python"
command -v python3 >/dev/null || { miss "python3 is missing: sudo apt install python3"; exit 1; }
ok "python3 $(python3 --version 2>&1 | cut -d' ' -f2)"

echo "== user"
id pi >/dev/null 2>&1 || { miss "user 'pi' doesn't exist on this system — change User/Group in the systemd units to your own user and run this script again."; exit 1; }
ok "user 'pi' found"

echo "== code to $OPT"
install -d -m 755 "$OPT" "$OPT/web" "$OPT/data"
install -m 644 homeyreports.py "$OPT/"
install -m 755 homey-reports-archiver.py homey-reports-backfill.py homey-reports-server.py "$OPT/"
install -m 644 schema.sql "$OPT/"
install -m 644 web/index.html "$OPT/web/"
install -m 644 data/homey-overview-backfill.example.jsonl "$OPT/data/"
ok "files placed"

echo "== config"
install -d -m 750 -o root -g pi "$ETC"
if [ -e "$ETC/config.ini" ]; then
    ok "$ETC/config.ini already exists, left unchanged"
else
    install -m 640 -o root -g pi config.ini.example "$ETC/config.ini"
    ok "$ETC/config.ini created from the example"
    echo "      Fill it in by hand (or leave [homey] empty if /etc/homey-influx/config.ini already exists):"
    echo "      sudo nano $ETC/config.ini"
fi
install -m 640 -o root -g pi config.ini.example "$ETC/config.ini.example"

echo "== database directory"
install -d -m 750 -o pi -g pi "$VAR"
ok "$VAR ready"

echo "== systemd units"
install -m 644 systemd/homey-reports-archiver.service systemd/homey-reports-archiver.timer \
               systemd/homey-reports-server.service /etc/systemd/system/
systemctl daemon-reload
ok "units placed"

echo "== testing the connection to Homey"
if sudo -u pi python3 "$OPT/homey-reports-archiver.py" --test --config "$ETC/config.ini"; then
    ok "connection to Homey works"
else
    miss "failed — fill in [homey] url and api_key: sudo nano $ETC/config.ini, then run this script again."
    exit 1
fi

echo "== starting services"
systemctl enable --now homey-reports-server.service
systemctl enable --now homey-reports-archiver.timer
ok "homey-reports-server is running, homey-reports-archiver.timer is active (every day at 08:10)"

PORT=$(sed -n 's/^port *= *//p' "$ETC/config.ini" | head -1)
PORT=${PORT:-8091}
echo
echo "Done. The analysis page is at http://$(hostname -I | awk '{print $1}'):${PORT}"
echo "Got older 'Homey Overview' emails you'd like to load too? See README.md"
echo "('Backfill') for how to build your own source file and load it with:"
echo "  sudo -u pi python3 $OPT/homey-reports-backfill.py"
