# Appliance Clock Sync

> **Dec 18, 2026: SmartThings now needs a paid API plan ($4.99/mo), so its calls fail with
> HTTP 402.** Power alerts now come from a home heartbeat instead (below). Clocks are no
> longer set automatically: the "Power back" alert tells you to tap **Sync time** in the
> SmartThings app. To bring automatic clocks back after subscribing, set the repo variable
> `ST_ENABLED` to `1`.

## Home heartbeat (power detection)

`heartbeat.sh` runs every minute from cron on a device at home on plain wall power (not on
a UPS), and writes `<now>,<boot time>` to the `HOME_HEARTBEAT` repo variable using a
fine-grained token (this repo only, Variables read/write) kept in `~/.heartbeat_token`.
No ping for 4 minutes = "Power OUT". When pings return, a restarted device means the power
came back ("Power back", tap Sync time); a device that never restarted means it was the
internet ("Home back online", not counted as an outage).

Resets the Samsung range and microwave clocks after power outages, with no taps.

A GitHub Actions job sends the current St. Thomas time to both appliances through
SmartThings. It skips an appliance that is offline or cooking.

GitHub's own schedule (:13 and :43) is best-effort and often runs only every few hours,
so a cron-job.org job starts the workflow every 15 minutes through the GitHub API
(`POST /repos/tmckague-Antilles/appliance-clock-sync/actions/workflows/sync.yml/dispatches`
with body `{"ref":"main"}`), using a fine-grained GitHub token limited to this repo with
Actions read/write. The GitHub schedule stays as a backup. After an outage the clocks
are right again within about 15 minutes of the power coming back. The repo is public
for unlimited free Actions minutes; nothing secret is in it.

## Power alerts (the house's power watcher)

Every 2 minutes (cron-job.org) the job asks SmartThings whether the range and microwave are
online. Both offline = power out: an urgent "Power OUT at home" push. Back online = "Power back
at home" with how long it was out, and the clocks are reset right away (otherwise about every
30 minutes). Each alert adds what WAPA Outage Watch's map says about Feeder 7A, so an internet
outage (which also knocks the appliances off SmartThings) isn't mistaken for a power cut.

Each run also writes the house's status and 14 days of outages to `home.enc` on the `status`
branch, encrypted with the `HOME_KEY` secret (the same secret is set in wapa-outage-alerts,
and a copy is in `~/.appliance-clock-sync/home_key`). WAPA Outage Watch shows it on its page
and keeps its own 7A alerts quiet while this check is running. `seed.enc` holds outages from
before the history was kept (encrypted with `TOKEN_KEY`); it's merged once.

### Older notes

When both appliances drop off SmartThings, the job sends a "Power out" push through
ntfy.sh, and a "Power back" push with the outage length when they return. Times come
from SmartThings' online/offline timestamps, so they are accurate to a few minutes even
though the job runs every 15. One appliance going offline alone does not alert. Outages
shorter than the gap between runs can be missed. The ntfy channel name is the
`NTFY_TOPIC` secret (also in `~/.appliance-clock-sync/ntfy_topic`); anyone who knows it
can read the alerts, so keep it private. The outage record lives inside `tokens.enc`.

If the cron-job.org job starts failing with HTTP 401, the GitHub token expired: make a
new one and paste it into the job's Authorization header.

The time is set with an undocumented SmartThings command (the one behind the app's
"Sync time"), so a Samsung firmware update could break it.

## Pieces

- `sync.py` – renews SmartThings access when needed, then sets each clock.
- `.github/workflows/sync.yml` – the schedule; commits `tokens.enc` when access is renewed.
- `tokens.enc` – current SmartThings tokens, encrypted with the `TOKEN_KEY` secret.
- `authorize.py` – sign-in helper, only needed again if access is ever lost.

Repo secrets: `ST_CLIENT_ID`, `ST_CLIENT_SECRET`, `TOKEN_KEY`, `ST_INITIAL_REFRESH_TOKEN`, `NTFY_TOPIC`, `HOME_KEY`.
Repo variable: `DEVICE_IDS` (comma-separated SmartThings device IDs).
App credentials are also kept on the Mac in `~/.appliance-clock-sync/client.json`.

## If it stops working

GitHub emails you when a run fails. If the log says the token was rejected (HTTP 400/401
on renewal), sign in again: open the approval link below, approve, copy the address of the
"page not found" tab, then run

    python3 authorize.py "<that address>"

Approval link (client ID is in `~/.appliance-clock-sync/client.json`):
`https://api.smartthings.com/oauth/authorize?client_id=<CLIENT_ID>&response_type=code&redirect_uri=https%3A%2F%2Ftmckague-antilles.github.io%2Fclock-sync-callback&scope=r%3Adevices%3A%2A+x%3Adevices%3A%2A`

When the approval page asks for a location, pick your home, then click Authorize.

To run a sync right now: GitHub → Actions → Sync appliance clocks → Run workflow.
