// Error workflow for the triage system.
//
// On Error -> Write Failure (Postgres insert into run_failures) -> Notify
// (Telegram).
//
// Notify reads from the trigger node via $('On Error'), NOT from $json:
// Write Failure replaces the item in flight, so $json.execution.* is gone by
// the time Telegram runs. Referencing $json here yields "undefined" in the
// message -- a notification that looks like one and carries nothing.
//
// run_id leads the message because it is the join key to run_failures and
// spans; everything else is secondary detail.
import { workflow, node, trigger, expr, newCredential } from '@n8n/workflow-sdk';

const onError = trigger({
  type: 'n8n-nodes-base.errorTrigger',
  version: 1,
  config: { name: 'On Error' },
});

const writeFailure = node({
  type: 'n8n-nodes-base.postgres',
  version: 2.8,
  config: {
    name: 'Write Failure',
    parameters: {
      operation: 'insert',
      schema: { __rl: true, mode: 'list', value: 'public' },
      table: { __rl: true, mode: 'list', value: 'run_failures' },
      columns: {
        mappingMode: 'defineBelow',
        value: {
          run_id: expr('{{ $json.execution.id }}'),
          workflow_id: expr('{{ $json.workflow.id }}'),
          workflow_name: expr('{{ $json.workflow.name }}'),
          node_name: expr('{{ $json.execution.error.node.name }}'),
          error_message: expr('{{ $json.execution.error.message }}'),
          error_stack: expr('{{ $json.execution.error.stack }}'),
        },
      },
    },
    credentials: { postgres: newCredential('insight-pg') },
  },
});

const notify = node({
  type: 'n8n-nodes-base.telegram',
  version: 1.2,
  config: {
    name: 'Notify',
    parameters: {
      resource: 'message',
      operation: 'sendMessage',
      chatId: '6296063827',
      text: "=🔴 insight-nexus failure\nrun_id: {{ $('On Error').item.json.execution.id }}\nworkflow: {{ $('On Error').item.json.workflow.name }}\nerror: {{ $('On Error').item.json.execution.error.message.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').slice(0,400) }}",
      additionalFields: { parse_mode: 'HTML' },
    },
    credentials: { telegramApi: newCredential('insight-bot') },
  },
});

export default workflow('error-handler', 'Error Handler')
  .add(onError)
  .to(writeFailure)
  .to(notify);
