# External watchdog (healthchecks.io check-in)

The dead-man's switch in `workflows/switch.workflow.ts` can only alert while
n8n's scheduler is alive. If the scheduler dies, the switch dies with it and
nobody is told. This directory is the independent layer that notices.

It is a **systemd user timer on the laptop**, not part of n8n and not part of
the FastAPI service. Every 10 minutes it reads two freshness ages from the
local Postgres and pings [healthchecks.io](https://healthchecks.io) only when
both pass. If n8n dies, the rows go stale, the ping is withheld, and
healthchecks.io sends the alert. If the laptop or the timer dies, the pings
stop and healthchecks.io sends the alert. The recursion bottoms out at
healthchecks.io on purpose; nothing here tries to monitor the monitor.

```
n8n scheduler
  ├─ heartbeat (15m) ──> run_ledger  run_id = 'heartbeat:<ms>'
  └─ switch (1h) ──────> run_ledger  run_id = 'switch_alive:<ms>'
                              │
laptop systemd timer (10m) ───┘  SELECT ages FROM 127.0.0.1:5432
        │ both fresh?
        ├─ yes ──> GET https://hc-ping.com/<uuid>
        └─ no  ──> no ping (the alarm)
                        │
              healthchecks.io (OnCalendar *:0/10, grace 25m)
                        └─ email / Telegram / webhook
```

## Assertions and why these windows

`watchdog.py` runs one query and checks two ages, both computed with the
database's `now()` (so laptop/DB clock skew does not matter):

| Marker | Written by | Cadence | Freshness limit | Why |
| --- | --- | --- | --- | --- |
| `heartbeat:<ms>` | `heartbeat.workflow.ts` | 15 min | **≤ 30 min** | Two missed beats. One flaky execution stays quiet; a dead scheduler is caught within 30 min. |
| `switch_alive:<ms>` | `switch.workflow.ts` | 60 min | **≤ 2 h** | Two missed runs. Catches a switch that is unpublished, disabled, or erroring even while the heartbeat is fine. |

The timer fires every 10 minutes. Healthchecks is configured with the same
`*:0/10` OnCalendar schedule and a **25-minute grace**: it alerts after 35
minutes with no ping. That tolerates two missed timer runs (or one short
suspend) without flapping.

Worst-case detection of a dead n8n scheduler: the last heartbeat is at most
15 min old when the scheduler dies, it is stale 30 min later, the watchdog's
next 10-minute tick withholds the ping, and healthchecks alerts 25 min after
the first missed scheduled ping. **About 55–65 minutes after the scheduler
dies.** A switch-only failure
is slower by design: 2 h freshness + up to 10 min + 25 min grace, so about
2 h 35 min.

The script **always exits 0**. A non-zero exit would show in
`systemctl --user status`, but it would not wake anyone; a withheld ping does.
DB errors, missing config, and ping failures all mean "no ping".

## 1. Create the healthchecks.io check

The free Hobbyist plan (20 checks, email notifications) is enough. No card.

1. Sign in at <https://healthchecks.io> and click **Add Check**.
2. Name: `insight-nexus watchdog`.
3. Schedule: choose **OnCalendar** and enter `*:0/10` (the same expression as
   `watchdog.timer`). If you prefer the simple form, use **Period 10 minutes**
   and **Grace Time 25 minutes**; the effect is the same.
4. Grace Time: **25 minutes**.
5. Save, then copy the **Ping URL** (`https://hc-ping.com/<uuid>`).
6. Notifications: email is enabled by default for the account address and is
   sufficient. For a second channel you can use healthchecks.io's hosted
   Telegram integration: message [@HealthchecksBot](https://healthchecks.io/integrations/telegram/)
   and confirm the link. That uses healthchecks.io's bot, **not** the Clara bot
   and **not** any token from n8n. A generic webhook integration also works.
7. Use **Send Test Notification** on the check page to prove your alert
   channel before relying on it.

The ping URL is a capability URL: anyone who has it can keep the check green.
Treat it like a secret. Do not commit it.

## 2. Configure `.env`

The units load `~/insight-nexus/.env` through `EnvironmentFile=`. Add:

```sh
# healthchecks.io ping URL (capability secret; never commit)
HEALTHCHECK_URL=https://hc-ping.com/<uuid>
```

`POSTGRES_DSN` is already there. The watchdog only reads `run_ledger`; it does
not write. The database stays bound to `127.0.0.1:5432`; nothing is exposed on
Tailscale or the LAN.

## 3. Install

```sh
cd ~/insight-nexus
./deploy/watchdog/install.sh
sudo loginctl enable-linger "$USER"   # keep the user timer alive after logout
```

`install.sh` is idempotent, refuses to run as root, and refuses if the checkout
is not `~/insight-nexus`, `.env`/`.venv`/`psycopg` are missing, or
`POSTGRES_DSN`/`HEALTHCHECK_URL` are empty. It symlinks both units into
`~/.config/systemd/user/`, reloads systemd, and (re)starts `watchdog.timer`.

### Timer or cron?

Systemd user timer, mirroring `deploy/agent-service.service`:

- no root and no `/etc` edits, unlike a system crontab;
- `Persistent=true` runs once after a suspend/boot instead of silently missing
  the slot, and `systemctl --user list-timers` shows the next run;
- logs go to the journal with the service's own name;
- the unit files are versioned in this repo, so there is no crontab drift.

A user crontab would also work. The timer was chosen for consistency with the
existing service and for `Persistent=`/journal visibility.

## 4. Verify

Before the first ping, the switch must be running the version that writes
`switch_alive`. The draft of `GdY1wvy1yGgV9R1n` has already been updated from
this branch (6 nodes, including **Write Switch Alive**); the **active** version
still has 5 nodes until a human publishes it. Open the workflow in the n8n UI
and **publish it** (agents must not call MCP `publish_workflow`). Then:

```sh
# 1. Dry run: query + verdict, no ping. This prints both ages.
set -a; . ./.env; set +a
.venv/bin/python deploy/watchdog/watchdog.py --dry-run

# Expected within one switch run (hourly) after publishing:
#   heartbeat_age=... switch_alive_age=...
# If switch_alive_age=never, the new switch is not published/running yet.

# 2. Send the first real ping.
systemctl --user start watchdog.service
journalctl --user -u watchdog.service -n 20 --no-pager

# 3. Confirm the timer is scheduled and the service result is success.
systemctl --user list-timers watchdog.timer
systemctl --user show watchdog.service -p Result -p ExecMainStatus
```

"Last Ping" on the healthchecks.io check page should update after step 2. If
the dry run says `withholding ping`, fix the row/config first; do not install a
watchdog that can never be green.

## 5. Fire drill (prove the alert end to end)

This is the only proof that matters: the alert path, not the green path.

1. In the n8n UI, **unpublish/deactivate** the heartbeat workflow
   `2dJSNwg6EwuVwXXd`. Do not use MCP for this.
2. Watch the watchdog:

   ```sh
   journalctl --user -u watchdog.service -f
   systemctl --user list-timers watchdog.timer
   ```

   While the heartbeat is still fresh the log says `fresh [...]` and the ping
   is sent. About 30 minutes after the last heartbeat it changes to
   `withholding ping: heartbeat is ... min old`.
3. Wait. Healthchecks.io alerts after its 25-minute grace, so the email (or
   Telegram/webhook) arrives **roughly 55–65 minutes after the heartbeat
   stops**. Use **Send Test Notification** first if you want to prove the
   channel independently.
4. The published switch will also send its own Telegram alert at the 1-hour
   mark. That is expected: the heartbeat really is stale. Two independent
   alerts are the point.
5. Restore the heartbeat in the UI. Wait for the next 15-minute beat, then
   `systemctl --user start watchdog.service`. The log returns to `fresh` and
   healthchecks.io returns to **up** on the next ping.

To drill the switch leg instead, unpublish `GdY1wvy1yGgV9R1n` and leave the
heartbeat running. The alert arrives after ~2 h 35 min. It is slower because
the switch only runs hourly; that is the trade-off for not paging on one
missed run.

For a much faster check of the "no ping" path without touching n8n, create a
throwaway healthchecks check with Period 1 minute and Grace 1 minute, point
`HEALTHCHECK_URL` at it temporarily, and stop the timer. Do not leave the
throwaway URL in `.env`.

## 6. Logs, restart, uninstall

```sh
journalctl --user -u watchdog.service -n 50 --no-pager
journalctl --user -u watchdog.service -f

systemctl --user restart watchdog.timer
systemctl --user stop watchdog.timer

systemctl --user disable --now watchdog.timer
rm -f ~/.config/systemd/user/watchdog.service ~/.config/systemd/user/watchdog.timer
systemctl --user daemon-reload
```

After editing a unit file, re-run `./deploy/watchdog/install.sh` (or
`systemctl --user daemon-reload` and restart the timer).

## Limits

The watchdog proves **freshness**, not correctness, and it does not survive
the laptop dying locally — the missing ping does. See
[`docs/external-check-in.md`](../../docs/external-check-in.md) for the full
"what each layer catches / does not catch" table, including the honest gaps
(Telegram delivery is not part of the marker, a long suspend alerts, and
healthchecks.io itself is the recursion bottom).
