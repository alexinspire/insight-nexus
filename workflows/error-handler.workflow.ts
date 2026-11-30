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
    credentials: { postgres: newCredential('Postgres account') },
  },
});

export default workflow('error-handler', 'Error Handler')
  .add(onError)
  .to(writeFailure);
