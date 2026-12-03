# External check-in: the three layers

## STATUS: CURRENT (VPS) — 2026-12-03

The laptop watchdog was **not ported**. On the VPS there is no layer 2: no
`watchdog.timer`, no systemd user unit, and no process outside n8n reading
`run_ledger`.

* **The heartbeat pings healthchecks.io directly.** The VPS heartbeat workflow
  `whrNhWfyw5my2HQb` (published, 15-minute cadence) reads the ping URL from
  `public.app_config` — key `healthcheck_url` — and issues the outbound GET from
  its last two nodes. The healthchecks.io check owns both numbers: **period
  15 m, grace 15 m**.
* **Alerting on the switch is via the error workflow, not a liveness marker.**
  The VPS switch `awF2zgFeAVVz84Q2` (published, hourly) sets
  `errorWorkflow = oqym0j4GuiffnnWt`. The heartbeat has **no** error workflow,
  by design: a heartbeat failure must surface as a *withheld ping*, not as a
  second in-band alert that could mask the missing ping.
* **Consequence for the layering.** The old design asked an external process to
  read `run_ledger` and ping only if the rows were fresh. The VPS design asks
  the heartbeat itself to ping from its final node, and leaves the
  "is the ledger row fresh?" reading to the hourly switch, which already alerts
  to Telegram on a stale `heartbeat:*`. The direct ping proves the workflow ran
  to its last node and that the outbound call left; the switch proves the ledger
  row exists. Neither one alone is the old layer 2.
* **The laptop watchdog is retired / dev-only.** `deploy/watchdog/` remains in
  the repo and still describes the laptop topology below; it is not installed on
  the VPS. The laptop itself is build-only + rollback until the 48-hour window
  closes, then decommissioned.
* **The 48-hour check is a different procedure.** For the observation-window
  verification (heartbeat count, max gap, freshness, `run_failures`, disk, plus
  the manual healthchecks.io "no Down event" line) follow
  `docs/vps-observation.md`. For the current alerting topology see
  `docs/vps-alerting.md`.

The three-layer diagram, the failure matrix and the operating rule below are the
**laptop** design: 10-minute watchdog timer, 30 m / 2 h freshness limits, 25 m
grace. They are kept as history. On the VPS the chain is two hops —
n8n heartbeat → healthchecks.io — and the thresholds that matter are the
heartbeat's 15-minute period and the check's 15-minute grace.

---

> **Superseded by the above.** Everything below this line is the pre-VPS record:
> it describes the laptop watchdog, the healthchecks schedule built around it,
> and the fire drill that proved that path. It is kept as history, not as
> current guidance.

The dead-man's switch (`workflows/switch.workflow.ts`) alerts when the
heartbeat stops writing to `run\_ledger`. But the switch is itself an n8n
workflow: if the n8n scheduler dies, the heartbeat and the switch stop together
and nothing alerts. This is the residual risk recorded as M.6 / N.5 in the
build log. The fix is not a better switch; it is a watcher outside n8n.

There are three layers. Each one is allowed to depend on the layer below it;
the bottom is allowed to be a managed service.

```
layer 1  in n8n ────────── heartbeat (15m) + switch (1h)
             writes ────── run\_ledger: heartbeat:<ms>, switch\_alive:<ms>
                                   │
layer 2  laptop systemd ───────────┘  watchdog.timer every 10m
             reads run\_ledger over 127.0.0.1, asserts:
               heartbeat\_age  ≤ 30m
               switch\_age     ≤ 2h
             pings only if both pass
                                   │
layer 3  healthchecks.io ──────────┘  OnCalendar \*:0/10, grace 25m
             no ping ──> email / Telegram / webhook
```

## Layer 1 — n8n writes its own liveness proof

* `heartbeat.workflow.ts` already writes `heartbeat:<ms>` every 15 minutes.
* `switch.workflow.ts` now writes `switch\_alive:<ms>` on every run, as a
parallel branch from the hourly trigger. Same `run\_ledger` columns as the
heartbeat row (`run\_id`, `route`, `latency\_ms`, `status`).
* The insert is parallel to the alert chain on purpose: a failed marker insert
must not suppress the stale-heartbeat Telegram alert. The external watchdog
will notice the missing marker separately.

**Catches:** whether the n8n scheduler actually fired the workflow and reached
the database.

**Does not catch:** anything if the scheduler is dead (nothing runs), and it
does not prove the Telegram send succeeded — the marker is written by a sibling
branch, not after the alert node. A broken Clara credential is invisible to
this layer; it shows up in n8n execution history, not in `run\_ledger`.

## Layer 2 — laptop systemd user timer

`deploy/watchdog/watchdog.py` plus `watchdog.service` / `watchdog.timer`.

Every 10 minutes it opens a local `psycopg` connection using `POSTGRES\_DSN`
from `.env`, runs one aggregate query, and checks:

|Assertion|Limit|Catches|
|-|-|-|
|newest `heartbeat:\*`|≤ 30 min|heartbeat stopped; n8n scheduler dead; router/DB path broken|
|newest `switch\_alive:\*`|≤ 2 h|switch unpublished, disabled, erroring, or scheduler dead|

It pings the healthchecks.io URL only when both pass. It exits 0 in every case:
a stale row, a DB error, a missing `HEALTHCHECK\_URL`, or a failed ping all mean
"withhold the ping", which is the alarm. There is no partial credit and no
self-hosted alerting in this layer.

**Catches:** a dead n8n scheduler, a dead heartbeat, a dead/unpublished switch,
and a Postgres query failure. It is a separate OS process from n8n, so killing
the n8n container (or Docker itself) does not stop the timer.

**Does not catch:** the laptop dying, the user session going away without
linger, the timer being disabled, the laptop sleeping longer than the grace
period, or the network being down. In all of those cases this layer stops
pinging — which is exactly how layer 3 finds out. It also does not prove the
heartbeat is semantically useful; a workflow that writes a row with a broken
route is still "fresh".

### Why the watcher is on the laptop, not a VPS

The original sketch put layer 2 on a separate VPS. It was removed from this
design because the laptop timer already satisfies the requirement that matters:
it is a different OS process from n8n, so it survives the failure being
monitored. The one failure a local timer cannot survive is the laptop dying,
and that is precisely the failure layer 3 detects by the absence of pings. A
VPS would add a second host, a second deployment path, and a
Tailscale/Postgres exposure problem without covering a failure mode this design
misses. If the laptop is expected to be off for long periods, a VPS is the
natural upgrade: move the same script and timer there and expose Postgres to
the tailnet read-only.

## Layer 3 — healthchecks.io

One check, OnCalendar `\*:0/10`, grace 25 minutes. Healthchecks.io is a managed
"ping arrives or it doesn't" service. It is deliberately not self-hosted.

**Catches:** the laptop being off or dead, the systemd user timer stopping, the
watchdog process crashing before it pings, the laptop losing network, and a
long suspend. It also catches layer 2 being misconfigured (no ping ever).

**Does not catch:** healthchecks.io itself being down or the check being
paused/deleted. That is the recursion bottom. If the alerting service is down,
there is no alert; this is accepted rather than solved by another layer. Use
two notification channels (email + Telegram/webhook) so one transport failing
does not hide the alert, and check healthchecks.io's status page if you suspect
this.

## Failure matrix

|Failure|Who notices|How|Rough delay|
|-|-|-|-|
|n8n scheduler dies|layer 2, then layer 3|heartbeat goes stale, ping withheld|55–65 min|
|heartbeat workflow fails but scheduler lives|layer 1 and layer 2|switch Telegram alert; heartbeat stale|1 h (Telegram), \~55–65 min (healthchecks)|
|switch workflow fails/unpublished|layer 2, then layer 3|`switch\_alive` goes stale, ping withheld|\~2 h 35 min|
|Postgres down|layer 1 (executions fail) and layer 2|query error, ping withheld|\~35 min|
|watchdog timer dies|layer 3|no pings|\~35 min|
|laptop dies / sleeps long / loses network|layer 3|no pings|\~35 min|
|Clara/Telegram broken|n8n execution history, not the marker|no internal alert; healthchecks channel still works|manual|
|healthchecks.io down|nobody|no pings are evaluated|until it recovers|
|clock on the DB jumps|layer 2 gives a false result|ages are relative to DB `now()`|—|
|compromised laptop|nobody|rows and pings can be forged|—|

## What this design deliberately does not do

* It does not make the switch self-monitoring. A process cannot prove its own
scheduler is alive.
* It does not self-host the outermost alerter. That would put the recursion
back on the same laptop.
* It does not expose Postgres. The watchdog is local; Tailscale and the LAN
never see port 5432.
* It does not use the Clara Telegram bot token outside n8n. Layer 3 uses
healthchecks.io's own email/webhook/Telegram integration.
* It does not treat "no ping" as anything other than failure. There is no
"maintenance mode" that silently suppresses the alarm.

## Operating rule

When you change a threshold, change it in both places that care:

* `HEARTBEAT\_MAX\_AGE\_MIN` / `SWITCH\_ALIVE\_MAX\_AGE\_MIN` in `.env` (layer 2), and
* the schedule/grace on the healthchecks.io check (layer 3), if the timer
cadence changes.

The defaults assume heartbeat 15m, switch 1h, watchdog 10m, grace 25m. Keep the
heartbeat and switch published and active; an unpublished switch over a
published heartbeat is exactly the M.6 failure this document exists for.

YYYY-MM-DD: fire drill closed. Heartbeat 2dJS... unpublished HH:MM →

healthchecks email HH:MM → republished + triggered HH:MM → Up HH:MM.

Alert path proven end-to-end.


- **2026-12-01** — Fire drill closed (Appendix O.5). Heartbeat
  `2dJSNwg6EwuVwXXd` unpublished ~16:10Z (see ledger for the exact
  last-successful row before 17:47:57Z); healthchecks alert email
  received ~16:55Z; republished + manual-triggered 17:47:56Z
  (execution 1085, fresh ledger row at 17:47:57.005Z); healthchecks
  returned to Up. Proven end-to-end: watchdog stopped pinging when
  heartbeat crossed 30 min → healthchecks alerted at ~55–65 min →
  restore returned the check to Up.

- Switch `GdY1wvy1yGgV9R1n` also fired its own Telegram alert at
  <HH:MM>Z (independent of healthchecks). Both alert paths proven.
