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
      includeOtherFields: true,
      assignments: {
        assignments: [
          { id: 'message', name: 'message', value: 'heartbeat',                                 type: 'string' },
          { id: 'run_id',  name: 'run_id',  value: expr("{{ 'heartbeat:' + Date.now() }}"),     type: 'string' },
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
      specifyBody: 'keypair',
      bodyParameters: {
        parameters: [
          { name: 'message',     value: expr('{{ $json.message }}') },
          { name: 'run_id',      value: expr('{{ $json.run_id }}') },
          { name: 'deadline_ms', value: expr('{{ 5000 }}') },
        ],
      },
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
    credentials: { postgres: newCredential('Postgres account') },
  },
})

export default workflow('heartbeat', 'Scheduled Heartbeat')
  .add(everyFifteenMinutes)
  .to(setMessage)
  .to(callRouter)
  .to(writeLedger)
