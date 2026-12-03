# Post-window cutover and laptop decommission

This is the **only** ordered checklist for the end of the 48-hour observation:
reconcile the VPS checkout, install the committed service unit and the
retention timer, verify the runtime end to end, then retire the laptop.
`docs/vps-observation.md` proves the window; this document acts on that proof.

Two things are deliberately fused here:

* The VPS is already the runtime, but its checkout still runs the
  **migration-time** code. Repo `main` is ahead of it.
* The laptop is still a complete copy and therefore still the **rollback
  target**. It stops being one at step 7, not before.

Everything through step 6 can be undone (step 8). Step 7 cannot. Each step is
executed by a human on the named host: the agent's shell denies `sudo`,
`systemctl`, `docker` and remote access, and this document changes nothing on
its own.

## Why step 1 exists: repo `main` is ahead of the VPS

The VPS checkout at `/root/insight-nexus` was pulled at migration time. Since
then these merges landed on `main`; none of them is on the VPS yet:

|PR|What it adds|First needed by|
|-|-|-|
|#31|`deploy/vps/verify_observation.py` + `docs/vps-observation.md`|step 0 (read-only check)|
|#32|`deploy/vps/agent-service.service` + `install.sh` (`${BIND_HOST}` from `.env`)|step 3|
|#33|current-state docs for trigger decision / external check-in|nothing in this runbook|
|#34|the correct `app_config` ping key (`healthcheck_url`)|already seeded on the VPS; docs only|
|#35|`force_flush()` + `shutdown()` on FastAPI stop|step 5 (tail spans survive a restart)|
|#36|`deploy/vps/retention.{py,service,timer}` + `install-retention.sh`|step 4|

The live unit at `/etc/systemd/system/agent-service.service` is untracked and
was hand-installed with a literal bind address. Step 1 brings the checkout up
to `main`; step 3 then replaces that unit with the committed copy. Installing
step 3 or 4 **before** step 1 fails on a missing file, which is the good
outcome — check it.

## 0. Preconditions — the window must PASS first

Do not start the cutover unless all of this is true. It is the same evidence
`docs/vps-observation.md` defines; this section only restates the gate.

On the VPS host, from the repo checkout, with `POSTGRES_DSN` in the
environment — the script reads it and never takes it as an argument. The
verifier landed in #31, so it may not exist in the VPS checkout yet; run it
from `origin/main` without changing the checkout. `git show` writes only to
`/tmp`, and the script itself is read-only
(`default_transaction_read_only=on`), so this touches neither the runtime nor
the tree:

```sh
cd /root/insight-nexus
git fetch origin
git show origin/main:deploy/vps/verify_observation.py > /tmp/verify_observation.py

set -a; . ./.env; set +a
.venv/bin/python /tmp/verify_observation.py \
  --since '<the start recorded at migration>' \
  --until '<the recorded end>' \
  --disk
```

Step 1 later reconciles the checkout properly. The SQL fallback in
`deploy/vps/verify-observation.sql` can be read the same way
(`git show origin/main:deploy/vps/verify-observation.sql`) if you prefer psql.

`--since`/`--until` must carry an offset, and `--since` must be the instant
recorded at migration, not the rounded statement (the discrepancy is explained
in `docs/vps-observation.md`). Keep the text and `--json` output as the record.

All of these must pass:

|Check|Threshold|
|-|-|
|heartbeat count|≥ 180 of ~192 beats|
|heartbeat max gap|≤ 35 min|
|heartbeat freshness|newest beat ≤ 20 min before `--until`|
|`run_failures`|exactly 1|
|disk free|≥ 2 GiB on `/`|
|healthchecks.io|Up, and **no Down event** in `--since`..`--until` (manual, Log tab)|

The last row is manual and mandatory: the script can prove rows were written,
not that a ping left the host. Record the Log-tab observation next to the
script output.

**GO/NO-GO 0.** GO only if the script prints `SUMMARY: PASS` **and** the
healthchecks line is recorded. Any FAIL, a Down event, or a missing line is
NO-GO: stop here and investigate. Do not "start the reconcile anyway" — the
decision to retire the laptop depends on this evidence.

## 1. Reconcile code on the VPS

```sh
cd /root/insight-nexus

# What is actually deployed now, and is the tree clean? Keep `before` for the
# venv decision below (same shell; otherwise paste the printed hash).
before=$(git rev-parse HEAD); echo "before: $before"
git status --porcelain

git fetch origin
git checkout main
git pull --ff-only
```

`git pull --ff-only` is the normal path: it refuses to create a merge commit on
a deployment checkout and fails loudly if the local branch has diverged.

**If the checkout is dirty.** `git status --porcelain` lines starting with `??`
are untracked (`.env`, `.venv`); they do not block a fast-forward and must be
left alone. Lines with `M`/`A`/`D` in the first two columns are tracked edits.
Inspect them before touching anything:

```sh
git diff                 # tracked edits, unstaged
git log origin/main..HEAD --oneline   # local commits not on origin/main
```

* If `git log origin/main..HEAD` is **empty** and `git diff` contains nothing
  you need, the checkout is only a deployment with no local work to keep:
  discard the edits with

  ```sh
  git reset --hard origin/main
  ```

  Hard reset is the right tool here *because* the VPS checkout is a deployment,
  not a workspace: there is no local change worth preserving, and a half-merged
  fast-forward is worse. It does not touch untracked `.env`/`.venv`.
* If there **are** local commits, stop. Do not reset: they are unique work and
  may be the only copy. Resolve by hand and record what you did.

Then confirm the code actually moved. The tip may be newer than #36 (this
document's own merge adds a commit), so test ancestry rather than equality:

```sh
git merge-base --is-ancestor 5f35068 HEAD && echo "retention commit present"
git log -1 --oneline
git log -1 --format='%h %s' -- service/main.py service/tracing.py
test -f deploy/vps/retention.py && echo "retention.py present"
test -f deploy/vps/agent-service.service && echo "unit present"
grep -n 'shutdown_tracing' service/main.py
```

Expected: `retention commit present`, `retention.py present`, `unit present`,
and `service/main.py` at the shutdown/flush commit (#35). If any is missing,
the checkout did not update — fix that before continuing.

**Venv: only if dependencies changed.** #31–#36 did not touch `pyproject.toml`
or `constraints.txt`, so the normal case is a **code-only update** with no
reinstall. This compares the pre-pull commit to the new one, so it measures
exactly what the pull changed on this host:

```sh
git diff --name-only "$before"..HEAD -- pyproject.toml constraints.txt
```

(If the shell was restarted, replace `"$before"` with the hash printed above.)
Empty output means keep the existing venv. If it is non-empty, reinstall the
project into it (the venv lives under `/root`, so this needs root):

```sh
sudo /root/insight-nexus/.venv/bin/pip install -e ".[dev]" -c constraints.txt
```

The service is still running the old code at this point: a code update on disk
changes nothing until step 3 restarts the unit. That is the safe order.

## 2. Put `BIND_HOST` in the untracked `.env`

The committed unit binds `${BIND_HOST}`, expanded by systemd from
`/root/insight-nexus/.env`. That value must be the **docker0 / host-gateway**
address — the one containers resolve as `host.docker.internal`. This host has
no firewall, so binding that single address *is* the access control. Never bind
all interfaces.

Find it, then append it only if it is not already set:

```sh
ip -4 addr show docker0
grep -Eq '^[[:space:]]*(export[[:space:]]+)?BIND_HOST=[^[:space:]]' \
  /root/insight-nexus/.env || {
  addr=$(ip -4 -o addr show docker0 | awk '{print $4}' | cut -d/ -f1 | head -n 1)
  printf 'BIND_HOST=%s\n' "$addr" >> /root/insight-nexus/.env
}
grep -nE 'BIND_HOST=' /root/insight-nexus/.env
```

`install.sh` refuses an empty or missing `BIND_HOST` rather than guessing one,
so a wrong value is caught before the unit is written. `.env` is untracked and
must stay that way: never `git add` it, and never paste the address into a
tracked file, a PR, or a chat message.

## 3. Install the committed unit (replaces the hand-installed one)

```sh
cd /root/insight-nexus
sudo deploy/vps/install.sh --dry-run   # prints the bind it will use; changes nothing
sudo deploy/vps/install.sh             # install -m 0644 + daemon-reload + enable --now
sudo systemctl restart agent-service.service
```

The installer replaces `/etc/systemd/system/agent-service.service`, reloads
systemd and runs `systemctl enable --now`. On a unit that is already active,
`enable --now` is a **no-op** — it does not re-exec the process — so the
explicit `restart` is what picks up the new `ExecStart` and the step 1 code.
That restart is the brief downtime; the healthchecks check has a 15-minute
grace and tolerates it.

Confirm the installed unit is the committed one and that the bind resolved:

```sh
sudo diff -u deploy/vps/agent-service.service /etc/systemd/system/agent-service.service
systemctl cat agent-service.service
systemctl show agent-service.service -p ExecStart -p EnvironmentFiles
ss -ltnp '( sport = :8000 )'    # local address must be the docker0 gateway
systemctl status agent-service.service --no-pager
```

`diff` prints nothing when the installed copy matches the repo. `ExecStart`
must show the concrete docker0 gateway address after `--host` — not an empty
argument — and the listener must be that one address (not a wildcard bind).
If either is wrong, fix `.env` and repeat this step.

## 4. Install retention, then exercise it

The timer is installed here but does not fire on install; the pruner is run by
hand once, dry first.

```sh
cd /root/insight-nexus
sudo deploy/vps/install-retention.sh --dry-run   # prints units and destination
sudo deploy/vps/install-retention.sh             # installs + enables the timer
systemctl list-timers retention.timer --no-pager # next run ~04:00 local
```

Dry run by hand (no root, read-only at the server), then record the counts:

```sh
cd /root/insight-nexus
set -a; . ./.env; set +a
.venv/bin/python deploy/vps/retention.py --dry-run
```

Expect one line per table (`run_ledger`, `spans`, `run_idempotency`,
`run_failures`) with the cutoff and the would-delete count, then
`dry run: no rows were changed.` Review the counts before deleting anything:
a count that looks like "everything" means the cutoff or the DSN is wrong, not
that a big cleanup is due.

Then run it live **through the installed unit**, so the unit itself is proven
and the output lands in the journal with the same environment the 04:00 run
will use:

```sh
sudo systemctl start retention.service
systemctl status retention.service --no-pager
journalctl -u retention.service -n 60 --no-pager
```

Record the `deleted N rows` line for each table and the total. `app_config` is
configuration, never telemetry, and is not in the pruner. Never run this
against the laptop database — it is the recovery copy.

## 5. Restart and verify end to end

The service restarted in step 3, but run the full check now that retention has
also been installed. `/healthz` only proves the process is listening; it can
answer while the model endpoint is dead, so a real route call is mandatory.

```sh
systemctl status agent-service.service --no-pager

set -a; . /root/insight-nexus/.env; set +a
curl -fsS "http://$BIND_HOST:8000/healthz"
```

Then a real `POST /v1/route` on the host (a distinct `run_id` makes the row
easy to find; the `Idempotency-Key` must be exactly `run_id:step`):

```sh
curl -fsS -X POST "http://$BIND_HOST:8000/v1/route" \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: cutover-smoke-1:1' \
  -d '{
    "run_id": "cutover-smoke-1",
    "tenant": "default",
    "agent_id": "triage",
    "step": 1,
    "messages": [{"role": "user", "content": "my invoice is wrong"}],
    "tool_results": [],
    "deadline_ms": 20000,
    "trace": null
  }'
```

Expect `{"route": ..., "latency_ms": ..., "run_id": "cutover-smoke-1", ...}`.
An `Idempotency-Key` that does not match the body is a 400; an unknown field is
a 422 (`extra="forbid"`).

Now prove the writes, using the same sourced `$POSTGRES_DSN`:

```sh
# The route row this POST just wrote.
psql "$POSTGRES_DSN" -c \
  "SELECT run_id, route, status, created_at FROM public.run_ledger
   WHERE run_id = 'cutover-smoke-1';"

# Spans for it. Export is batched: allow a few seconds; #35 flushes the tail
# on stop, so a missing span is not explained by "the process exited". Spans
# are only exported when the service's .env selects the Postgres exporter
# (OTEL_EXPORTER=postgres); an empty result is a real failure, not noise.
psql "$POSTGRES_DSN" -c \
  "SELECT span_id, name, duration_ms FROM public.spans
   WHERE run_id = 'cutover-smoke-1' ORDER BY start_time LIMIT 10;"

# The heartbeat path from inside the n8n container to this service. The
# heartbeat writes its ledger row only after Call Router returns, so a fresh
# row here is the container -> host.docker.internal -> service proof.
psql "$POSTGRES_DSN" -c \
  "SELECT run_id, status, created_at, now() - created_at AS age
   FROM public.run_ledger WHERE starts_with(run_id, 'heartbeat:')
   ORDER BY created_at DESC LIMIT 1;"
```

Finally, healthchecks.io: wait up to one full 15-minute period, then open the
**VPS** check's Log and confirm it is Up after the restart and has no new Down
event. The heartbeat pings only after it has written its ledger row, so this
line and the fresh `heartbeat:` row are two views of the same successful run.

## 6. GO/NO-GO before decommission

All rows must be green. This is the last gate before the irreversible step:
step 7 is allowed only after every line here is true.

|#|Evidence|Green means|
|-|-|-|
|1|`systemctl show -p ExecStart`|`--host` is the docker0 gateway, not empty, not all interfaces|
|2|`diff` vs `deploy/vps/agent-service.service`|no output: the committed unit is installed|
|3|`systemctl status`|`active (running)`, no restart loop|
|4|`curl /healthz`|HTTP 200 only; not sufficient on its own|
|5|real `POST /v1/route`|200 with `route`, `latency_ms`, matching `run_id`|
|6|`run_ledger` for `cutover-smoke-1`|exactly one row, fresh|
|7|`spans` for `cutover-smoke-1`|at least one span (requires `OTEL_EXPORTER=postgres` in `.env`)|
|8|newest `heartbeat:` row|fresh, and written after the step 3 restart|
|9|healthchecks.io|Up, no new Down since the restart|
|10|retention dry run + live run|counts recorded; timer scheduled at ~04:00|

**GO** only when 1–10 hold. **NO-GO** on any failure: do not decommission; use
step 8 (still reversible), then diagnose. In particular, a host `curl` that
works while the `heartbeat:` row stays stale means the bind is not the address
containers reach — a wrong `BIND_HOST`, not a model failure.

## 7. Decommission the laptop — IRREVERSIBLE

**IRREVERSIBLE.** Everything through step 6 can be undone by stopping the new
VPS unit and re-enabling the laptop (step 8). After this step the laptop is no
longer a rollback target; re-enabling its units is not a supported recovery.

Only after **GO** in step 6. Every action is `[human]`; the agent cannot run
any of them. Order matters: silence the duplicate signal first, remove the
fallback last.

1. **Record the evidence.** Observation output (text + `--json`) with the exact
   `--since`/`--until`, the healthchecks Log observation, the step 5 response
   and SQL rows, and the step 4 delete counts. `[human]`
2. **Deactivate the laptop heartbeat and switch workflows** in the laptop n8n
   UI (`http://localhost:5678`). Deactivate (unpublish); keep the workflow
   definitions — they cost nothing and document what the rollback was.
   Deactivate the laptop error-handler too if it duplicates Telegram alerts.
   `[human]`
3. **Stop and disable the laptop agent-service:**
   `systemctl --user disable --now agent-service.service`. `[human]`
4. **Stop and disable the laptop watchdog timer:**
   `systemctl --user disable --now watchdog.timer`. `[human]`
5. **Pause the laptop healthchecks.io check.** Pause it; do not delete it, so
   its history stays readable. `[human]`
6. **Remove the laptop MCP entry** from `~/.config/opencode/opencode.json` so
   no agent session can reach the retired laptop n8n. `[human]`
7. **Leave the laptop data in place**: the n8n volume, the laptop Postgres
   volume, and `~/insight-nexus`. Deleting them is a separate, later change
   with its own PR; nothing here requires it. `[human]`
8. **Do not stop, restart or edit anything on the VPS** as part of this step.
   It is the runtime that was just verified. `[human]`

After step 7 the VPS is the only runtime. The laptop keeps its data but is no
longer a recovery path; the next change to the VPS is normal work, not
rollback.

## 8. Rollback (valid through step 6 only)

If a check in steps 1–6 fails, restore the verified state instead of pushing
forward. The VPS checkout and unit can stay as they are; the laptop runs its
own checkout and its own `.env`, so it recovers independently.

```sh
# VPS: take the new unit out of service (this is the intended outage).
# The unit file stays installed; recovery is systemctl enable --now later.
sudo systemctl disable --now agent-service.service
```

```sh
# Laptop: re-enable what step 7 would have retired.
systemctl --user enable --now agent-service.service
systemctl --user enable --now watchdog.timer
```

Then, on the laptop:

* Re-activate the heartbeat and switch workflows in the laptop n8n UI and let
  one heartbeat run complete.
* Resume the laptop healthchecks.io check and confirm it is Up.
* Re-add the laptop MCP entry to `~/.config/opencode/opencode.json`.

While the VPS unit is stopped its published workflows keep running and will
fail loudly (failed executions, Telegram alerts). That noise is the rollback in
progress, not a second incident; the laptop is the runtime again.

Reverting the VPS checkout is **not** required for rollback; the laptop is
self-contained. Two caveats: rows already deleted by the step 4 live run are
gone (old telemetry only, and the laptop database was never pruned), and once
step 7 has run this section no longer describes a rollback — recovery from
there is a rebuild.

## What to keep in the record

Do not commit secrets. Keep outside the repo: the observation output and
healthchecks Log note, `git rev-parse HEAD` before and after step 1, the
resolved `ExecStart`, the `/healthz` status, the real `POST` response, the
`run_ledger`/`spans` rows, the retention counts per table, and the timestamp of
each `[human]` action in step 7.
