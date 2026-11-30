// DEV-ONLY SMOKE TEST — not part of the triage system.
//
// Proves that a production execution failure reaches the error workflow and
// lands in run_failures. It publishes a PUBLIC webhook at /webhook/error-canary
// and points an HTTP Request at a dead port on purpose.
//
// NEVER create this workflow on prod.
// Procedure: create -> setWorkflowSettings.errorWorkflow -> publish ->
// GET /webhook/error-canary -> expect exactly one run_failures row ->
// unpublish -> archive. See Appendix G, checkpoint 3.
import { workflow, node, trigger } from '@n8n/workflow-sdk';

const canaryHook = trigger({
  type: 'n8n-nodes-base.webhook',
  version: 2,
  config: {
    name: 'Canary Hook',
    parameters: {
      path: 'error-canary',
      httpMethod: 'GET',
      responseMode: 'onReceived',
    },
  },
});

const callDeadEnd = node({
  type: 'n8n-nodes-base.httpRequest',
  version: 4.5,
  config: {
    name: 'Call Dead End',
    parameters: {
      method: 'GET',
      url: 'http://host.docker.internal:9999/nope',
      options: { timeout: 2000 },
    },
  },
});

export default workflow('error-canary', 'Error Canary')
  .add(canaryHook)
  .to(callDeadEnd);
