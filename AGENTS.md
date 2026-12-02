\# AGENTS.md — insight-nexus



n8n owns time/access/side-effects; Python owns judgment. Workflows: `workflows/\\\*.workflow.ts` (Workflow SDK). Service: `service/` + `router/` + `evals/`.



\## Hard rules

\- NEVER call `publish\\\_workflow` / `unpublish\\\_workflow`. A human publishes in the n8n UI. (Shell denies — docker/ssh/scp/systemctl/sudo — live in opencode.json; not repeated here.)

\- Never commit to `main`. Branch per change, open a PR. CI is the authority, not your report.

\- Never add, remove, or rename a kwarg on `router/classify.py`'s `\\\_chat`. `evals/record.py` hashes `\\\*\\\*kw`; any change invalidates every cassette and the accuracy gate.

\- Do not hand-edit `evals/cassettes/`. Do not claim "tests pass" — run `./scripts/check.sh` and quote its output.



\## Workflow build loop

\- `search\\\_nodes` takes `queries\\\[]` (array), not `query`. `get\\\_node\\\_types` per node before writing.

\- `validate\\\_workflow` before every create/update. `create\\\_workflow\\\_from\\\_code` saves a DRAFT — it does not publish.

\- `create\\\_workflow\\\_from\\\_code` is \*\*credential-name-blind\*\*: it assigns a same-type credential, not the named one. Always check `autoAssignedCredentials` and fix with `update\\\_workflow` → `setNodeCredential` \*\*by credential ID\*\* before publishing.

\- `update\\\_workflow` edits the DRAFT; `versionId != activeVersionId` until a human publishes. `get\\\_workflow\\\_details` returns multiple versions — read only top-level `active`/`activeVersionId`, never grep node params from it.

\- `execute\\\_workflow` is ASYNC: returns `{executionId, status:"started"}`. Read the result separately with `get\\\_workflow\\\_execution`.

\- On this MCP fork `isError: None` means SUCCESS.



\## Seam (n8n → Python)

\- `POST /v1/route` body is the full §3.4 envelope: `{run\\\_id, tenant, agent\\\_id, step, messages\\\[], tool\\\_results\\\[], deadline\\\_ms, trace}`. Pydantic models are `extra="forbid"` — unknown fields → 422.

\- Header `Idempotency-Key: {run\\\_id}:{step}` must match the body, else 400.

\- The workflow's own Postgres node writes `run\\\_ledger`; the service returns `{route, latency\\\_ms, run\\\_id, cached}`.



\## Green

\- `PATH="$PWD/.venv/bin:$PATH" ./scripts/check.sh` is the sole definition of green (needs `.env` with `POSTGRES\\\_DSN`). CI runs exactly this.

\- Worktree must be LF before `mcp\\\_validate.py` (it reads the worktree, not the git blob). If `file` reports CRLF: `sed -i 's/\\\\r$//' <file>`.



\## Environment — live VPS (the runtime)

\- n8n \*\*2.48.7\*\* at `https://ai.viralgen.app`; MCP is \*\*tailnet-only\*\* via `tailscale serve --http=8080` → `/mcp-server/http`. The literal tailnet MCP URL and Bearer token live in the OpenCode config outside this repo — never write a tailnet hostname or private IP into tracked files (the guard test forbids it).

\- VPS workflows: triage `5IWlv3shMPpl91BL` (telegramTrigger, published); heartbeat `whrNhWfyw5my2HQb` (published, 15m); switch `awF2zgFeAVVz84Q2` (published, hourly, `errorWorkflow=oqym0j4GuiffnnWt`); error-handler `oqym0j4GuiffnnWt` (published).

\- VPS credentials: `insight-pg` (`mJdet2lEBr2dEA4Y`, postgres); `insight-bot` (`CWUlLZypfnGxgyJ8`, telegramApi, chat `6296063827`).

\- Postgres: container `insight-pg` on `n8n0\_n8n-net`, published on `127.0.0.1:5433`, db/user `insight`; tables from `migrations/0001\_init.sql`.

\- Python service: system `agent-service.service`, binds the \*\*default-bridge / docker0 gateway\*\* — the address `host.docker.internal` resolves to — \*\*not\*\* the custom compose network's gateway. Verify inside the container: `require('dns').lookup('host.docker.internal')`. It must never bind all interfaces (there is no host firewall).

\- Heartbeat pings healthchecks.io from its last two nodes, reading `app\_config.healthcheck\_url`. The laptop watchdog is \*\*not\*\* ported.



\## Environment — laptop (dev / rollback until decommissioned)

\- n8n 2.49.8 → `http://localhost:5678`, MCP `/mcp-server/http`. Service `service.main:app` on `:8000`; containers reach it at `host.docker.internal:8000`.

\- Laptop Postgres `n8n-postgres`, db `n8n`, tables `run\\\_ledger`/`run\\\_failures`/`spans`/`run\\\_idempotency`. Credential "Postgres account" (`4NbOAUkkJcxPnKo6`), Telegram "Clara" (`LOhHvYqBSH23u3xA`). Laptop workflow IDs: triage `5yRBvzH004HSWZcb`, heartbeat `2dJSNwg6EwuVwXXd`, switch `GdY1wvy1yGgV9R1n`, error-handler `QhfcnW6KGiqHLjtB`. \*\*Never use these IDs on the VPS.\*\*

\- The repo `.env` holds a stale `N8N\\\_MCP\\\_TOKEN` (401); `scripts/mcp\\\_\\\*.py` need the live token (from `\\\~/.n8n\\\_mcp\\\_token` or the OpenCode config).

\- External check-in (`deploy/watchdog/`): systemd user timer on the laptop, 10 min, queries local `127.0.0.1:5432`, requires `heartbeat:\\\*` ≤30m and `switch\\\_alive:\\\*` ≤2h, pings `HEALTHCHECK\\\_URL`. Always exits 0; a missing ping is the alarm. Retired on the VPS.



\## VPS instance safety

\- The VPS n8n contains many unrelated production workflows. Only `create\\\_workflow\\\_from\\\_code` may be used for new workflows.

\- NEVER call `update\\\_workflow`, `archive\\\_workflow`, `unpublish\\\_workflow`, `restore\\\_workflow\\\_version`, `move\\\_workflows\\\_to\\\_folder`, or any other write against a workflow ID that was not created in this session. Treat every other workflow ID as read-only.

\- Creating a draft is not permission to publish it; a human publishes in the UI.



\## Don't commit

\- `workflows/telegram-smoke.workflow.ts` (untracked leftover; everything else of concern is in `.gitignore`).

