// workflows/switch.workflow.ts
// Dead-man's switch: hourly, alert on Telegram if the heartbeat has gone stale
// -- i.e. no run_ledger row with run_id LIKE 'heartbeat:%' in the last hour.
//
// The heartbeat fires every 15 minutes (workflows/heartbeat.workflow.ts), so a
// 1-hour threshold means four missed beats before we alert. Shorter gaps are
// deliberately silent: one flaky execution should not page anyone.
//
// Liveness proof: every run also writes a `switch_alive:<ms>` row. If this
// workflow stops running -- scheduler dead, workflow unpublished, node broken
// -- the marker goes stale, which is what deploy/watchdog/watchdog.py checks.
// The insert is a parallel branch, NOT part of the alert chain: a failed
// insert must not stop the stale-heartbeat alert above it.
//
// Scope, stated as non-claims:
//   - This only fires if the n8n scheduler is alive. If the scheduler itself
//     dies, nothing runs here and nothing is sent. deploy/watchdog/ on the
//     laptop is the independent layer for that (it watches switch_alive).
//   - A gap shorter than the threshold will not alert, by design.
//
// The query is an aggregate, so it always returns exactly one row (last_beat
// NULL when the table has no heartbeat rows at all) -- the IF never sees an
// empty item list. `stale` is true when there is no beat, or the newest one is
// older than the threshold.
//
// Alert text is HTML-escaped and truncated to <=400 chars, same as
// workflows/error-handler.workflow.ts. String(...) coerces a Date/ISO value so
// .replaceAll() cannot blow up on a non-string driver return.
import { workflow, node, trigger, expr, newCredential } from '@n8n/workflow-sdk';

const everyHour = trigger({
  type: 'n8n-nodes-base.scheduleTrigger',
  version: 1.4,
  config: {
    name: 'Every Hour',
    parameters: {
      rule: {
        interval: [{ field: 'hours', hoursInterval: 1 }],
      },
    },
  },
});

const checkHeartbeat = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.8,
  config: {
    name: 'Check Heartbeat',
    parameters: {
      resource: 'database',
      operation: 'executeQuery',
      query: `SELECT max(created_at) AS last_beat,
       (max(created_at) IS NULL OR max(created_at) < now() - interval '1 hour') AS stale
FROM run_ledger
WHERE run_id LIKE 'heartbeat:%';`,
    },
    credentials: { postgres: newCredential('Postgres account') },
  },
});

// Same column shape as the heartbeat's ledger write. `route` and `latency_ms`
// are placeholders: this row is a liveness marker, not a routed request.
const writeAlive = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.8,
  config: {
    name: 'Write Switch Alive',
    parameters: {
      operation: 'insert',
      schema: { __rl: true, mode: 'list', value: 'public' },
      table: { __rl: true, mode: 'list', value: 'run_ledger' },
      columns: {
        mappingMode: 'defineBelow',
        value: {
          run_id: expr("{{ 'switch_alive:' + Date.now() }}"),
          route: 'switch',
          latency_ms: 0,
          status: 'ok',
        },
      },
    },
    credentials: { postgres: newCredential('Postgres account') },
    // A marker write is a side effect, not part of the alert decision. If it
    // fails, the execution continues and the stale-heartbeat alert still runs;
    // the watchdog sees the missing marker on its own.
    onError: 'continueRegularOutput',
  },
});

const isStale = node({
  type: 'n8n-nodes-base.if',
  version: 2.4,
  config: {
    name: 'Is Stale',
    parameters: {
      conditions: {
        combinator: 'and',
        options: { caseSensitive: true, leftValue: '', typeValidation: 'strict', version: 1 },
        conditions: [
          {
            leftValue: expr('{{ $json.stale }}'),
            operator: { type: 'boolean', operation: 'equals' },
            rightValue: true,
          },
        ],
      },
    },
  },
});

const alert = node({
  type: 'n8n-nodes-base.telegram',
  version: 1.2,
  config: {
    name: 'Alert',
    parameters: {
      resource: 'message',
      operation: 'sendMessage',
      chatId: '6296063827',
      text: "=🟠 Dead-man switch: no heartbeat since {{ String($json.last_beat ?? 'never (no heartbeat row)').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').slice(0,400) }}",
      additionalFields: { parse_mode: 'HTML' },
    },
    credentials: { telegramApi: newCredential('Clara') },
  },
});

// Explicit "fresh = do nothing" branch. An unwired false output is a silent
// drop; a NoOp makes the intent visible on the canvas.
const nothing = node({
  type: 'n8n-nodes-base.noOp',
  version: 1,
  config: {
    name: 'Nothing',
    parameters: {},
  },
});

export default workflow('switch', 'Dead-man Switch')
  .add(everyHour)
  .to(checkHeartbeat)
  .to(isStale.onTrue(alert).onFalse(nothing))
  // Fan out from the same trigger: the liveness marker runs every time,
  // independently of whether the heartbeat check above is stale or fresh.
  .add(everyHour)
  .to(writeAlive);
