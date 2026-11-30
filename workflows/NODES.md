# Node cheat sheet (tier 1)

Nodes that appear in (almost) every workflow, with exact param shape.
This file is a CACHE. Source of truth = `mcp_out/nodes/<id>.txt` (tier 2).

- Tier 1 (this file)      — always in context.
- Tier 2 (mcp_out/nodes/) — full `get_node_types` output. Read with
                            `jq -r '.definitions'` (raw file is JSON-escaped).
- Tier 3 (discovery)      — search_nodes({queries:[...]}) -> get_node_types.
                            Never guess a node id or a param name.

Drift: `scripts/validate_nodes.py` re-fetches tier 1 and diffs
`workflows/nodes.lock` (sha256 of each `definitions`). Never edit a shape here
without re-running it.

Provenance: [F] fetched this session · [P3] F.6 · [ ] not fetched yet

## Core set (8)

### Manual Trigger  [F]  n8n-nodes-base.manualTrigger  version: 1
{} — no params.

### Webhook  [F]  n8n-nodes-base.webhook  version: 2.2
{ httpMethod?: 'GET'|'POST'|'PUT'|'PATCH'|'DELETE'|'HEAD',   // @default GET
  path?: string,                    // ':' = dynamic segment, webhookId prepended
  authentication?: 'none'|'basicAuth'|'headerAuth'|'jwtAuth'|'n8nOAuth2', // @default none
  requireExecuteAccess?: bool,
  multipleMethods?: bool,           // @default false
  responseMode?: 'onReceived'|'lastNode'|'responseNode'|'streaming',
  responseData?: 'allEntries'|'firstEntryJson'|'firstEntryBinary'|'noData',
  options?: { responseCode{values{responseCode,customCode}},
              responseHeaders{entries[{name,value}]}, responseContentType,
              rawBody, allowedOrigins, ipWhitelist, onlyRunIf } }
- authentication DEFAULTS TO 'none'. Do NOT add auth unless explicitly asked:
  n8n exposes inbound trigger URLs publicly by design. (builderHint)
- Credentials ONLY if auth != none: httpBasicAuth | httpHeaderAuth | jwtAuth.

### Schedule Trigger  [F]  n8n-nodes-base.scheduleTrigger  version: 1.4
{ rule: { interval: [ {
    field: 'seconds'|'minutes'|'hours'|'days'|'weeks'|'months'|'cronExpression',
    secondsInterval?, minutesInterval?, hoursInterval?, daysInterval?,
    weeksInterval?, monthsInterval?, triggerAtDayOfMonth?,
    triggerAtDay?: (0|1|2|3|4|5|6)[],   // 0 = Sunday
    triggerAtHour?: 0..23, triggerAtMinute?,
    expression?                         // ONLY when field='cronExpression'
  } ] },
  misfirePolicy?: 'coalesce'|'coalesce_owner'|'skip', misfireGraceSeconds? }

### HTTP Request  [P3]  n8n-nodes-base.httpRequest  version: 4.5
{ method, url, sendBody: true, contentType: 'json', specifyBody: 'keypair',
  bodyParameters: { parameters: [{ name, value }] },
  options: { response: { response: { responseFormat: 'json' } }, timeout: 30000 } }
- timeout is MS, @default 10000. Non-2xx / conn-refused errors unless neverError:true.
- Skipped in credential auto-assignment — wire with setNodeCredential. (F.9)

### Set  [P3]  n8n-nodes-base.set  version: 3.4
{ mode:'manual', includeOtherFields:true,
  assignments:{ assignments:[{ id, name, value, type }] } }

### Switch  [P3]  n8n-nodes-base.switch  version: 3.5   (mode 'rules')
{ mode:'rules', rules:{ values:[ { outputKey,
  conditions:{ options:{ caseSensitive:true, leftValue:'', typeValidation:'strict' },
    conditions:[{ leftValue, operator:{ type:'string', operation:'equals' }, rightValue }],
    combinator:'and' } } ] } }
- Output index ZERO-BASED: .onCase(i,target) / sourceIndex.
- Fallback: options.fallbackOutput:'extra' -> index values.length.
- UNWIRED CASE = SILENT DROP. Wire every case + fallback.

### Postgres  [P3]  n8n-nodes-base.postgres  version: 2.8  (operation 'insert')
{ operation:'insert',
  schema:{ __rl:true, mode:'list', value:'public' },
  table: { __rl:true, mode:'list', value:'run_ledger' },
  columns:{ mappingMode:'defineBelow', value:{ col: expr } } }
- Credential key: postgres ("Postgres account", 4NbOAUkkJcxPnKo6, -> db n8n).
- Ops: select, update, upsert, deleteTable, executeQuery.

### Error Trigger  [F]  n8n-nodes-base.errorTrigger  version: 1
{} — no params. Wire Error Trigger -> alert node.

## Invariants (silent-failure class)
1. search_nodes takes queries[] (array), NOT query. (F.8)
2. get_node_types: nodeIds[] of {nodeId, resource?, operation?, mode?}; the
   discriminator must match search_nodes. Plain triggers need only {nodeId}.
3. Green run with 0 items is NOT success. Check item count after HTTP/DB/fetch.
4. httpRequest credential auto-assignment is skipped.
