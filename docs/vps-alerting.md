# VPS alerting

This describes the alerting topology for the insight-nexus workflows when they
run on the shared VPS n8n instance. The VPS also hosts unrelated production
workflows; nothing here authorises writing to them (see "VPS instance safety"
in `AGENTS.md`).

## Topology

```
heartbeat (15m)  schedule -> Set Message -> Call Router -> Write Ledger
                                                    -> Read app_config
                                                    -> GET healthchecks.io

switch (1h)      schedule -> query run_ledger for a fresh heartbeat:*
                         -> Telegram (Clara) when stale

error workflow   Error Trigger -> Write Failure (run_failures) -> Telegram
```

## Heartbeat pings healthchecks directly

The heartbeat's last node reads the ping URL from `public.app_config` and issues
an HTTP GET. A new healthchecks.io check (separate from the retired laptop
watchdog check) owns the schedule and grace period; if n8n's scheduler dies, the
heartbeat stops running and the ping is withheld, which is the alarm.

The URL is configuration, not code. Seed it on the VPS after applying
`migrations/0001_init.sql`:

```sql
INSERT INTO public.app_config (key, value)
VALUES ('healthcheck_url', 'https://hc-ping.com/<uuid>')
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;
```

> 2026-12-03 — this section formerly documented the key as
> `heartbeat_ping_url`, which no node reads; the key above is the one the
> deployed `workflows/heartbeat.workflow.ts` queries, and a row seeded under the
> old name must be re-seeded under `healthcheck_url`.

Keep the URL out of git. `app_config` is created by the migration; it is a plain
key/value table, so additional workflow settings can live there without new DDL.

## Watchdog retired on the VPS

`deploy/watchdog/` is not installed on the VPS. There is no `watchdog.timer`
there and no process reading `run_ledger` from outside n8n. The heartbeat's
direct ping replaces it: both mechanisms detect a dead n8n scheduler by the
absence of an outbound signal, and the in-n8n ping removes the second host and
the Postgres exposure that the external watchdog needed.

## Dead-man switch kept; `switch_alive` marker dropped

The hourly dead-man switch stays. It still queries `run_ledger` for the newest
`heartbeat:<ms>` row and sends a Telegram alert when that row is older than the
threshold, so a heartbeat that runs but fails before writing the ledger still
raises an in-n8n alert.

The `switch_alive:<ms>` marker is dropped. The draft that wrote a liveness row
on every switch run is abandoned; no workflow reads that marker any more, so
writing it would only add rows. Consequence: nothing monitors the switch itself.
That is accepted for now: the switch is an in-n8n convenience alert, and the
heartbeat ping already covers the scheduler-death case that matters most.

## Error workflow unchanged

The error workflow keeps its existing shape: `Error Trigger` -> `Write Failure`
(insert into `public.run_failures`) -> `Notify` (Telegram, credential "Clara").
`run_failures.run_id` remains the join key to `spans` and `run_ledger`. No VPS
change is required for it beyond the tables created by `migrations/0001_init.sql`.

## Applying the schema

```sh
psql "$POSTGRES_DSN" -v ON_ERROR_STOP=1 -f migrations/0001_init.sql
```

The file is idempotent DDL only (`CREATE TABLE IF NOT EXISTS`,
`CREATE INDEX IF NOT EXISTS`), so re-running it against an existing database is
safe. It does not insert or modify data.
