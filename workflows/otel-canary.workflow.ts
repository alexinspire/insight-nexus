// DEV-ONLY SMOKE TEST — not part of the triage system.
//
// Proves the failure chain end to end for a PRODUCTION execution:
//   webhook -> POST /v1/route (deadline_ms: 1) -> Python 504 -> node error
//   -> error workflow -> run_failures row
// and that the failing span carries the execution id as run_id, so
// run_failures and spans join on it.
//
// deadline_ms: 1 makes Python raise 504 without needing the model to be slow
// or unreachable, so this needs no broken service -- and it exercises the 504
// path through n8n, which Appendix H.5 records as never having been done.
//
// Error workflows fire for PRODUCTION executions only (H.2), which is why this
// must be published and triggered over its webhook rather than run manually.
//
// NEVER create this workflow on prod.
// Procedure: create -> setWorkflowSettings.errorWorkflow -> publish ->
// GET /webhook/otel-canary -> expect one run_failures row and one ERROR span
// sharing run_id -> unpublish -> archive.
import { workflow, node, trigger, expr } from '@n8n/workflow-sdk';

const canaryHook = trigger({
  type: 'n8n-nodes-base.webhook',
  version: 2,
  config: {
    name: 'OTel Canary Hook',
    parameters: {
      path: 'otel-canary',
      httpMethod: 'GET',
      responseMode: 'onReceived',
    },
  },
});

const callRoute = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.5,
  config: {
    name: 'Call Route',
    parameters: {
      method: 'POST',
      url: 'http://host.docker.internal:8000/v1/route',
      sendBody: true,
      contentType: 'json',
      specifyBody: 'keypair',
      bodyParameters: {
        parameters: [
          { name: 'message', value: 'otel canary' },
          { name: 'run_id', value: expr('{{ $execution.id }}') },
          { name: 'deadline_ms', value: '1' },
        ],
      },
      options: {
        timeout: 30000,
        response: { response: { responseFormat: 'json' } },
      },
    },
  },
});

export default workflow('otel-canary', 'OTel Canary')
  .add(canaryHook)
  .to(callRoute);
