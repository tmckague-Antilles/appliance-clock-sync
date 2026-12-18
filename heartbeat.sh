#!/bin/sh
# Home power heartbeat: run every minute from cron on a device at home that is on
# plain wall power (NOT on a UPS or battery), e.g. a Raspberry Pi:
#
#   * * * * * /home/pi/heartbeat.sh
#
# It writes "<now>,<boot time>" to the HOME_HEARTBEAT repo variable. The GitHub job
# calls it a power cut when the pings stop, and uses the boot time to tell a real
# power cut (device restarted) from an internet outage (it didn't).
#
# Needs a fine-grained GitHub token for this repo only, with "Variables: Read and write",
# saved in ~/.heartbeat_token (chmod 600).

REPO="tmckague-Antilles/appliance-clock-sync"
TOKEN=$(cat "$HOME/.heartbeat_token") || exit 1
NOW=$(date +%s)
if [ -r /proc/stat ]; then
  BOOT=$(awk '/^btime/ {print $2}' /proc/stat)                      # Linux / Raspberry Pi
else
  BOOT=$(sysctl -n kern.boottime | sed 's/.*sec = \([0-9]*\).*/\1/')  # macOS
fi
BODY="{\"name\":\"HOME_HEARTBEAT\",\"value\":\"$NOW,$BOOT\"}"
API="https://api.github.com/repos/$REPO/actions/variables"

code=$(curl -s -o /dev/null -w '%{http_code}' -X PATCH "$API/HOME_HEARTBEAT" \
  -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.github+json" -d "$BODY")
if [ "$code" = "404" ]; then   # first run: create the variable
  curl -s -o /dev/null -X POST "$API" \
    -H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.github+json" -d "$BODY"
fi
