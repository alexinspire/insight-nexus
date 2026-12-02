# 48-hour observation: the VPS runtime

The runtime of insight-nexus — n8n with the triage, heartbeat, switch and
error-handler workflows, the Python agent-service, and Postgres — now lives on
the VPS. The laptop still has the previous copy and stays the **rollback
target** until a 48-hour observation window closes. Nothing is deleted on the
laptop before then, and nothing on the VPS is changed during the window.

The observation answers one question: *did the migrated runtime keep running
on its own for two days, with no human touching it?* That is not the same as
"it worked after the migration". It covers a full weekday/weekend boundary, at
least one n8n container restart opportunity, 192 expected heartbeats, ~48
hourly switch runs, and enough time for a credential or a route to fail for a
reason that a five-minute smoke test would not have hit.

This directory holds the scriptable half of that proof. The other half —
healthchecks.io staying Up — is manual and is described below.

## Window and the timing discrepancy

|Source|Start|End|
|-|-|-|
|Stated window (wall clock, +08)|2026-12-03 00:00 +08|2026-12-05 00:00 +08|
|Same instants in UTC|2026-12-02T16:00:00Z|2026-12-04T16:00:00Z|
|S.6 note (UTC)|~2026-12-02 15:2x UTC|~2026-12-04 15:2x UTC|

The S.6 record is roughly 40 minutes earlier than the rounded midnight
statement. Both are defensible; they are not the same window. **`--since` must
be the start actually recorded when the migration was done**, not the rounded
statement, and the value used must be written into the observation record. A
start that is later than the real one silently shortens the window and can hide
an outage near the beginning. The thresholds are relative to `--since`, so the
count check is the one that moves: 40 minutes is ~2.7 expected beats, which the
180-of-192 tolerance absorbs, but a start 3 hours late does not.

## The checks and their thresholds

All of these are computed by `verify_observation.py`; the same statements are
in `verify-observation.sql`.

|Check|Threshold|PASS means|FAIL means|
|-|-|-|-|
|heartbeat count|≥ 180 of ~192 (48 h × 4/h)|the heartbeat ran for essentially the whole window|12+ missed beats: a hole of 3 h or more, the scheduler stopped, or the DB path was broken|
|heartbeat max gap|≤ 35 min|at most one missed beat anywhere in the window (one miss = 30 min, +5 min jitter)|two consecutive misses (45 min) or worse|
|heartbeat freshness|newest beat ≤ 20 min before `--until`|the heartbeat was alive at the end of the window|it stopped shortly before the end, which a 48 h count can still pass|
|run_failures|exactly 1|no error-workflow row was added during the window|the error workflow fired (or the baseline row was removed); the tool prints every row with `id`, `created_at`, `run_id` so the new one is identifiable|
|disk free (`--disk` only)|≥ 2 GiB free on `/`|Postgres has room for WAL and the ledger for days|a full root filesystem stops Postgres, then n8n; 2 GiB is the "act now" line, not the "about to die" line|

Why these numbers, briefly: 180 of 192 is a 6.25 % tolerance, enough for a
restart or one maintenance window but not for a rhythm that is merely wrong.
The gap threshold is the one that sees *where* the hole was — a count alone
cannot. The freshness threshold is one cadence interval plus jitter, because
"still beating at the end" is the property the decommission decision depends
on. The `run_failures` baseline is exactly 1 because that is the observed count
before the window; it is a table-wide count, not window-scoped, since the
schema has no run-window semantics.

### What is deliberately not checked

* **healthchecks.io Up** — no API key in the environment. Manual, below.
* **The switch workflow's own health** — the VPS runtime has no
  `switch_alive:*` marker (see `docs/vps-alerting.md`). Its health is visible
  only in the n8n execution list, and Telegram alerts are the in-band signal.
* **Semantic correctness of a route** — a heartbeat row with a broken route is
  still a fresh row. The evals gate covers correctness; this covers liveness.

## Run the script (on the VPS)

The VPS Postgres is published on loopback only, so this runs **on the VPS
host**, in the repo checkout, as the user that already has `POSTGRES_DSN`
exported (the same environment `agent-service.service` gets). The script reads
`POSTGRES_DSN` from the environment and never constructs an address; do not put
the DSN on the command line (it would land in shell history).

```sh
# End of the window: use the start you recorded, and the recorded end.
python deploy/vps/verify_observation.py \
  --since '2026-12-02T16:00:00+00:00' \
  --until '2026-12-04T16:00:00+00:00' \
  --disk
```

```sh
# Machine-readable copy for the record / PR / decision log.
python deploy/vps/verify_observation.py \
  --since '2026-12-02T16:00:00+00:00' \
  --until '2026-12-04T16:00:00+00:00' \
  --disk --json
```

Notes:

* `--since` also accepts `+08:00` offsets, e.g.
  `2026-12-03T00:00:00+08:00` is the same instant as the `16:00Z` above.
* Timestamps **must** carry an offset. A naive value is rejected instead of
  being silently assumed UTC — the start exists in both +08 and UTC in the
  records, and guessing is the bug this flag prevents.
* `--until` defaults to now and `--since` to `--until` minus 48 h. At the end
  of the window, pass both explicitly so the record can be reproduced.
* Exit status is 0 only when every script-checkable check passes. A database
  error or a missing `POSTGRES_DSN` also exits 1, with `FAIL:` on stderr.
* The script writes nothing: it connects with
  `default_transaction_read_only=on`, so the server rejects a write even if the
  code had one. `docker system df` is printed for the record and never pruned.

A passing run has this shape (values from a real run, not a template):

```
=== insight-nexus VPS observation verification ===
window    : 2026-12-02T16:00:00+00:00 .. 2026-12-04T16:00:00+00:00 (48.0 h)
heartbeats: 191 in window (expected ~192)
max gap   : 30.0 min, ending 2026-12-03T04:15:00.000000+00:00
newest    : 6.2 min before --until

[PASS] heartbeat count      191 beats in window (expected ~192, minimum 180)
[PASS] heartbeat max gap    30.0 min (limit 35 min), ending 2026-12-03T04:15:00+00:00
[PASS] heartbeat freshness  newest beat 6.2 min before --until (limit 20 min)
[PASS] run_failures         count 1 (expected exactly 1)
[PASS] disk free            48.3 GiB free on / (minimum 2 GiB)

MANUAL  healthchecks.io Up is out of band (no API key here):
        ...

SUMMARY: PASS - 5/5 script-checkable checks passed. The window is not
verified until the healthchecks.io line above is recorded by a human.
```

## SQL fallback (same queries, for a manual/transparent run)

```sh
# From the repo checkout on the VPS. Edit the two window literals in the file
# to the recorded start and end first.
psql "$POSTGRES_DSN" -v ON_ERROR_STOP=1 -f deploy/vps/verify-observation.sql

# Same, with the server enforcing read-only for the whole session:
psql "$POSTGRES_DSN" \
     -c 'SET default_transaction_read_only = on' \
     -f deploy/vps/verify-observation.sql
```

The file contains four labelled statements: heartbeat count, largest gap (and
the ten largest gaps, to locate a hole), newest heartbeat age, and the
`run_failures` count plus every row. It is SELECT-only. `starts_with()` is used
instead of `LIKE` so `_` cannot act as a wildcard.

## Manual check: healthchecks.io is Up

This cannot be scripted here — there is no API key in the environment, and
adding one for a one-off observation would be a new secret to manage. It is
still a required line in the record.

1. Open healthchecks.io and the check that the **VPS** heartbeat pings (the
   check created for the migrated runtime, not the retired laptop watchdog
   check).
2. Open its **Log** tab.
3. Set the range to cover `--since` through `--until`.
4. Confirm there is **no Down event** in that range and that the check is
   currently Up.
5. Write down the result (and any Down timestamp) next to the script output.
   A Down event that the script did not catch means the check's grace period is
   tighter than the 35-minute gap threshold; investigate before decommissioning.

If a Down event exists, the observation has failed even if every script check
passed: the script proves the heartbeat wrote rows, healthchecks proves the
ping actually reached the outside world.

## S.6 decommission checklist (after the window closes)

Only after the script prints `SUMMARY: PASS`, the healthchecks line is
recorded, and a human has read both. Every item below is **human-executed**;
the agent's shell denies `systemctl`, `docker`, `ssh` and friends, so it cannot
do any of these.

The order matters: the laptop is the rollback. Stop the noisy duplicate first,
remove the fallback last.

1. **Record the evidence.** Script output (text and `--json`) plus the
   healthchecks Log observation, with the exact `--since`/`--until` used.
   `[human]`
2. **Stop the laptop heartbeat and switch workflows** (and the laptop
   error-handler if it duplicates Telegram alerts): disable them in the laptop
   n8n UI (`http://localhost:5678`). Disable, do not delete — they are the
   rollback. `[human]`
3. **Stop and disable the laptop agent-service:**
   `systemctl --user disable --now agent-service.service`. `[human]`
4. **Stop the laptop watchdog timer:**
   `systemctl --user disable --now watchdog.timer`. `[human]`
5. **Retire/pause the laptop healthchecks check.** Pause it so its history
   stays readable; do not delete it in the same step. `[human]`
6. **Remove the laptop MCP entry** from `~/.config/opencode/opencode.json` so
   no agent session reaches the retired laptop n8n. `[human]`
7. **Leave the laptop data in place** for a few days: the n8n volume, the
   laptop Postgres volume, and `~/insight-nexus`. Deleting them is a separate,
   later change with its own PR; nothing in this checklist requires it.
8. **Do not stop or restart anything on the VPS during or after the window as
   part of this checklist.** The VPS is the runtime that was just verified.

## Assumptions and limits

* `run_failures` is counted over the whole table, not the window. The baseline
  is exactly one row written before the window; any other row is new. If the
  baseline itself were removed, the tool reports `count 0` and fails, which is
  the correct conservative reading.
* `--until` is authoritative for the freshness check. Leave it out only for a
  quick mid-window look; use the recorded end for the decision.
* Disk figures are for the host root filesystem, which is where the container
  runtime and its volumes live. `docker system df` is informational.
* Times come from the database clock (`created_at`, and the age is relative to
  `--until` provided by the operator). Keep the VPS clock on NTP; a clock jump
  looks exactly like a cadence fault.
