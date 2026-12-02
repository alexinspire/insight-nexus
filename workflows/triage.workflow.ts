import { workflow, node, trigger, switchCase, expr, newCredential } from '@n8n/workflow-sdk';

const start = trigger({
  type: 'n8n-nodes-base.formTrigger',
  version: 2.6,
  config: {
    name: 'Start',
    parameters: {
      formTitle: 'Triage Router',
      formDescription: 'Describe the request in plain language. The router picks the branch.',
      formFields: {
        values: [
          { fieldLabel: 'Message', fieldName: 'message', fieldType: 'textarea', requiredField: true },
        ],
      },
    },
  },
});

const healthCheck = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.5,
  config: {
    name: 'Health Check',
    parameters: {
      method: 'GET',
      url: 'http://host.docker.internal:8000/healthz',
      options: { timeout: 5000 },
    },
  },
});

const setMessage = node({
  type: 'n8n-nodes-base.set',
  version: 3.4,
  config: {
    name: 'Set Message',
    parameters: {
      mode: 'manual',
      // false, not true: the §3.4 envelope is the whole body, so Health Check's
      // `status: "ok"` must not ride along (RouteEnvelope is extra="forbid").
      includeOtherFields: false,
      assignments: {
        assignments: [
          { id: 'run_id', name: 'run_id', value: expr('{{ $execution.id }}'), type: 'string' },
          { id: 'tenant', name: 'tenant', value: 'default', type: 'string' },
          { id: 'agent_id', name: 'agent_id', value: 'triage', type: 'string' },
          { id: 'step', name: 'step', value: 1, type: 'number' },
          { id: 'messages', name: 'messages', value: expr("{{ [{role: 'user', content: $('Start').item.json.message}] }}"), type: 'array' },
          { id: 'tool_results', name: 'tool_results', value: [], type: 'array' },
          { id: 'deadline_ms', name: 'deadline_ms', value: 5000, type: 'number' },
          { id: 'trace', name: 'trace', value: null, type: 'object' },
        ],
      },
    },
  },
});

const callRouter = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.5,
  config: {
    name: 'Call Router',
    parameters: {
      method: 'POST',
      url: 'http://host.docker.internal:8000/v1/route',
      sendHeaders: true,
      specifyHeaders: 'keypair',
      headerParameters: {
        parameters: [
          { name: 'Idempotency-Key', value: expr('{{ $json.run_id }}:1') },
        ],
      },
      sendBody: true,
      contentType: 'json',
      // Forward exactly what Set Message emitted — the full envelope and nothing
      // else. keypair would let a stray field back in; JSON does not.
      specifyBody: 'json',
      jsonBody: expr('{{ JSON.stringify($json) }}'),
      options: {
        timeout: 30000,
        response: { response: { responseFormat: 'json' } },
      },
    },
  },
});

const writeLedger = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.8,
  config: {
    name: 'Write Ledger',
    parameters: {
      operation: 'insert',
      schema: { __rl: true, mode: 'list', value: 'public' },
      table: { __rl: true, mode: 'list', value: 'run_ledger' },
      columns: {
        mappingMode: 'defineBelow',
        value: {
          run_id: expr('{{ $json.run_id }}'),
          route: expr('{{ $json.route }}'),
          latency_ms: expr('{{ $json.latency_ms }}'),
          status: 'ok',
        },
      },
    },
    credentials: { postgres: newCredential('insight-pg') },
  },
});

const routeByLabel = switchCase({
  version: 3.5,
  config: {
    name: 'Route By Label',
    parameters: {
      mode: 'rules',
      rules: {
        values: [
          { outputKey: 'code', conditions: { options: { caseSensitive: false, leftValue: '', typeValidation: 'strict' }, conditions: [{ leftValue: expr('{{ $json.route }}'), operator: { type: 'string', operation: 'equals' }, rightValue: 'code' }], combinator: 'and' } },
          { outputKey: 'workflow', conditions: { options: { caseSensitive: false, leftValue: '', typeValidation: 'strict' }, conditions: [{ leftValue: expr('{{ $json.route }}'), operator: { type: 'string', operation: 'equals' }, rightValue: 'workflow' }], combinator: 'and' } },
          { outputKey: 'schedule', conditions: { options: { caseSensitive: false, leftValue: '', typeValidation: 'strict' }, conditions: [{ leftValue: expr('{{ $json.route }}'), operator: { type: 'string', operation: 'equals' }, rightValue: 'schedule' }], combinator: 'and' } },
          { outputKey: 'remind', conditions: { options: { caseSensitive: false, leftValue: '', typeValidation: 'strict' }, conditions: [{ leftValue: expr('{{ $json.route }}'), operator: { type: 'string', operation: 'equals' }, rightValue: 'remind' }], combinator: 'and' } },
          { outputKey: 'strategy', conditions: { options: { caseSensitive: false, leftValue: '', typeValidation: 'strict' }, conditions: [{ leftValue: expr('{{ $json.route }}'), operator: { type: 'string', operation: 'equals' }, rightValue: 'strategy' }], combinator: 'and' } },
          { outputKey: 'research', conditions: { options: { caseSensitive: false, leftValue: '', typeValidation: 'strict' }, conditions: [{ leftValue: expr('{{ $json.route }}'), operator: { type: 'string', operation: 'equals' }, rightValue: 'research' }], combinator: 'and' } },
          { outputKey: 'unclear', conditions: { options: { caseSensitive: false, leftValue: '', typeValidation: 'strict' }, conditions: [{ leftValue: expr('{{ $json.route }}'), operator: { type: 'string', operation: 'equals' }, rightValue: 'unclear' }], combinator: 'and' } },
        ],
      },
      options: { fallbackOutput: 'extra', renameFallbackOutput: 'Fallback' },
    },
  },
});

const onCode = node({
  type: 'n8n-nodes-base.set',
  version: 3.4,
  config: {
    name: 'Handled: code',
    parameters: { mode: 'manual', includeOtherFields: true, assignments: { assignments: [{ id: 'b-code', name: 'branch', value: 'code', type: 'string' }] } },
  },
});

const onWorkflow = node({
  type: 'n8n-nodes-base.set',
  version: 3.4,
  config: {
    name: 'Handled: workflow',
    parameters: { mode: 'manual', includeOtherFields: true, assignments: { assignments: [{ id: 'b-workflow', name: 'branch', value: 'workflow', type: 'string' }] } },
  },
});

const onSchedule = node({
  type: 'n8n-nodes-base.set',
  version: 3.4,
  config: {
    name: 'Handled: schedule',
    parameters: { mode: 'manual', includeOtherFields: true, assignments: { assignments: [{ id: 'b-schedule', name: 'branch', value: 'schedule', type: 'string' }] } },
  },
});

// The remind branch is the only one with a real side effect: send the
// original message to Telegram. Write Ledger replaces the item in flight,
// so read the text from $('Set Message'), not $json — the envelope keeps the
// text at messages[0].content. Escape for parse_mode HTML and cap at 400
// chars, mirroring the Error Handler's Notify node.
const onRemind = node({
  type: 'n8n-nodes-base.telegram',
  version: 1.2,
  config: {
    name: 'Remind: Telegram',
    parameters: {
      resource: 'message',
      operation: 'sendMessage',
      chatId: '6296063827',
      text: "=🔔 Reminder\n{{ $('Set Message').item.json.messages[0].content.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').slice(0,400) }}",
      additionalFields: { parse_mode: 'HTML' },
    },
    credentials: { telegramApi: newCredential('insight-bot') },
  },
});

const onStrategy = node({
  type: 'n8n-nodes-base.set',
  version: 3.4,
  config: {
    name: 'Handled: strategy',
    parameters: { mode: 'manual', includeOtherFields: true, assignments: { assignments: [{ id: 'b-strategy', name: 'branch', value: 'strategy', type: 'string' }] } },
  },
});

const onResearch = node({
  type: 'n8n-nodes-base.set',
  version: 3.4,
  config: {
    name: 'Handled: research',
    parameters: { mode: 'manual', includeOtherFields: true, assignments: { assignments: [{ id: 'b-research', name: 'branch', value: 'research', type: 'string' }] } },
  },
});

const onUnclear = node({
  type: 'n8n-nodes-base.set',
  version: 3.4,
  config: {
    name: 'Handled: unclear',
    parameters: { mode: 'manual', includeOtherFields: true, assignments: { assignments: [{ id: 'b-unclear', name: 'branch', value: 'unclear', type: 'string' }] } },
  },
});

const onFallback = node({
  type: 'n8n-nodes-base.set',
  version: 3.4,
  config: {
    name: 'Handled: fallback',
    parameters: { mode: 'manual', includeOtherFields: true, assignments: { assignments: [{ id: 'b-fallback', name: 'branch', value: 'fallback', type: 'string' }] } },
  },
});

export default workflow('triage', 'Triage Router')
  .add(start)
  .to(healthCheck)
  .to(setMessage)
  .to(callRouter)
  .to(writeLedger)
  .to(
    routeByLabel
      .onCase(0, onCode)
      .onCase(1, onWorkflow)
      .onCase(2, onSchedule)
      .onCase(3, onRemind)
      .onCase(4, onStrategy)
      .onCase(5, onResearch)
      .onCase(6, onUnclear)
      .onCase(7, onFallback)
  );
