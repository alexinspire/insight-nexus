// workflows/heartbeat.workflow.ts
// Scheduled heartbeat: exercises model + DB every 15 minutes so run_ledger
// holds a fresh `heartbeat:<ms>` row. This is what the dead-man's switch
// watches. Deliberately deeper than /healthz, which returned `ok` with a
// dead model endpoint (F.10 / J.6).
import { workflow, node, trigger, expr, newCredential } from '@n8n/workflow-sdk'

const everyFifteenMinutes = trigger({
  type: 'n8n-nodes-base.scheduleTrigger',
  version: 1.4,
  config: {
    name: 'Every 15 Minutes',
    parameters: {
      rule: {
        interval: [{ field: 'minutes', minutesInterval: 15 }],
      },
    },
  },
})

const setMessage = node({
  type: 'n8n-nodes-base.set',
  version: 3.4,
  config: {
    name: 'Set Message',
    parameters: {
      mode: 'manual',
      // false, not true: the §3.4 envelope is the whole body, so no stray field
      // from the trigger can reach RouteEnvelope (extra="forbid").
      includeOtherFields: false,
      assignments: {
        assignments: [
          // Keep the 'heartbeat:' prefix: the dead-man's switch queries
          // run_id LIKE 'heartbeat:%'.
          { id: 'run_id',       name: 'run_id',       value: expr("{{ 'heartbeat:' + Date.now() }}"),                 type: 'string' },
          { id: 'tenant',       name: 'tenant',       value: 'default',                                              type: 'string' },
          { id: 'agent_id',     name: 'agent_id',     value: 'triage',                                               type: 'string' },
          { id: 'step',         name: 'step',         value: 1,                                                      type: 'number' },
          { id: 'messages',     name: 'messages',     value: expr("{{ [{role: 'user', content: 'heartbeat'}] }}"),     type: 'array' },
          { id: 'tool_results', name: 'tool_results', value: [],                                                     type: 'array' },
          { id: 'deadline_ms',  name: 'deadline_ms',  value: 5000,                                                   type: 'number' },
          { id: 'trace',        name: 'trace',        value: null,                                                   type: 'object' },
        ],
      },
    },
  },
})

const callRouter = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.5,
  config: {
    name: 'Call Router',
    parameters: {
      method: 'POST',
      url: 'http://host.docker.internal:8000/v1/route',
      sendHeaders: true,
      headerParameters: {
        parameters: [
          { name: 'Idempotency-Key', value: expr('{{ $json.run_id }}:1') },
        ],
      },
      sendBody: true,
      contentType: 'json',
      // Same as triage: forward the envelope Set Message emitted, nothing else.
      specifyBody: 'json',
      jsonBody: expr('{{ JSON.stringify($json) }}'),
      options: {
        response: { response: { response: { responseFormat: 'json' } } },
        timeout: 30000,
      },
    },
  },
})

const writeLedger = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.8,
  config: {
    name: 'Write Ledger',
    parameters: {
      operation: 'insert',
      schema: { __rl: true, mode: 'list', value: 'public' },
      table:  { __rl: true, mode: 'list', value: 'run_ledger' },
      columns: {
        mappingMode: 'defineBelow',
        value: {
          run_id:     expr('{{ $json.run_id }}'),
          route:      expr('{{ $json.route }}'),
          latency_ms: expr('{{ $json.latency_ms }}'),
          status:     'ok',
        },
      },
    },
    credentials: { postgres: newCredential('insight-pg') },
  },
})

// The ping URL lives in app_config, not in the workflow, so the healthchecks.io
// endpoint can be rotated without editing and republishing the workflow. There
// is deliberately no zero-row guard: until the app_config row exists the node
// yields no items and the ping below does not run, which is the intended state
// for this phase.
const readPingUrl = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.8,
  config: {
    name: 'Read Ping URL',
    parameters: {
      resource: 'database',
      operation: 'executeQuery',
      query: "SELECT value FROM public.app_config WHERE key = 'healthcheck_url' LIMIT 1;",
    },
    credentials: { postgres: newCredential('insight-pg') },
  },
})

// Healthchecks.io: an unauthenticated GET. A missing ping within the grace
// window is the alarm, so this node does not treat a non-2xx as an alert; the
// heartbeat's own run_ledger row is still written either way.
const pingHealthchecks = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.5,
  config: {
    name: 'Ping Healthchecks',
    parameters: {
      method: 'GET',
      url: expr('{{ $json.value }}'),
      authentication: 'none',
      options: { timeout: 10000 },
    },
  },
})

export default workflow('heartbeat', 'Scheduled Heartbeat')
  .add(everyFifteenMinutes)
  .to(setMessage)
  .to(callRouter)
  .to(writeLedger)
  .to(readPingUrl)
  .to(pingHealthchecks)
