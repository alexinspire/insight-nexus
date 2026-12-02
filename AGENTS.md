\# AGENTS.md — insight-nexus



n8n owns time/access/side-effects; Python owns judgment. Workflows: `workflows/\*.workflow.ts` (Workflow SDK). Service: `service/` + `router/` + `evals/`.



\## Hard rules

\- NEVER call `publish\_workflow` / `unpublish\_workflow`. A human publishes in the n8n UI. (Shell denies — docker/ssh/scp/systemctl/sudo — live in opencode.json; not repeated here.)

\- Never commit to `main`. Branch per change, open a PR. CI is the authority, not your report.

\- Never add, remove, or rename a kwarg on `router/classify.py`'s `\_chat`. `evals/record.py` hashes `\*\*kw`; any change invalidates every cassette and the accuracy gate.

\- Do not hand-edit `evals/cassettes/`. Do not claim "tests pass" — run `./scripts/check.sh` and quote its output.



\## Workflow build loop

\- `search\_nodes` takes `queries\[]` (array), not `query`. `get\_node\_types` per node before writing.

\- `validate\_workflow` before every create/update. `create\_workflow\_from\_code` saves a DRAFT — it does not publish.

\- `update\_workflow` edits the DRAFT; `versionId != activeVersionId` until a human publishes. `get\_workflow\_details` returns multiple versions — read only top-level `active`/`activeVersionId`, never grep node params from it.

\- `execute\_workflow` is ASYNC: returns `{executionId, status:"started"}`. Read the result separately with `get\_workflow\_execution`.

\- On this MCP fork `isError: None` means SUCCESS.



\## Seam (n8n -> Python)

\- `POST /v1/route` body `{message, run\_id, deadline\_ms}`; header `Idempotency-Key: {run\_id}:{step}`. The workflow's own Postgres node writes `run\_ledger`; the service returns `{route, latency\_ms, run\_id, cached}`.



\## Green

\- `PATH="$PWD/.venv/bin:$PATH" ./scripts/check.sh` is the sole definition of green (needs `.env` with `POSTGRES\_DSN`). CI runs exactly this.

\- Worktree must be LF before `mcp\_validate.py` (it reads the worktree, not the git blob). If `file` reports CRLF: `sed -i 's/\\r$//' <file>`.



\## Environment (single dev instance — there is no prod here)
- OpenCode config (`~/.config/opencode/opencode.json`, outside this repo): provider API keys and the n8n mcp Bearer token must be LITERAL (use the literal value, not `{env:VAR}` which is unreliable in V2).

\- The repo `.env` currently holds a stale `N8N_MCP_TOKEN` (401). `scripts/mcp_*.py` need the live token from the OpenCode config; export it for the command, never write it into the repo.

\- n8n 2.49.8 -> http://localhost:5678, MCP `/mcp-server/http`. Service `service.main:app` on `:8000`; containers reach it at `host.docker.internal:8000`.

\- Postgres `n8n-postgres`, db `n8n`, tables `run\_ledger`/`run\_failures`/`spans`/`run\_idempotency`. Credential "Postgres account" (`4NbOAUkkJcxPnKo6`).

\- Telegram credential "Clara", chat `6296063827`. Error handler `QhfcnW6KGiqHLjtB`.

\- Workflows: `5yRBvzH004HSWZcb` triage (unpublished, manual trigger); `2dJSNwg6EwuVwXXd` heartbeat (published, active, 15m); `GdY1wvy1yGgV9R1n` dead-man switch (published, active, hourly, 1h threshold). Its DRAFT now also writes a `switch_alive:<ms>` liveness row every run (6 nodes); the active version still has 5 nodes and needs a human publish in the UI. Until then the external watchdog will report `switch_alive_age=never`. A published switch over an unpublished heartbeat alarms hourly — keep them consistent.

\- External check-in (`deploy/watchdog/`): a separate systemd **user** timer `watchdog.timer` on the laptop, every 10 min, independent of n8n. It reads `POSTGRES_DSN` from `.env`, queries local `127.0.0.1:5432`, requires newest `heartbeat:*` ≤ 30 min **and** `switch_alive:*` ≤ 2 h, then pings `HEALTHCHECK_URL` (healthchecks.io, OnCalendar `*:0/10`, grace 25 min). It always exits 0; a missing ping is the alarm. Install with `./deploy/watchdog/install.sh` (human runs it; agents cannot use `systemctl`). The old Tailscale VPS is **not** in the monitoring path — do not add its address to tracked files.



\## VPS instance safety

\- The VPS n8n contains unrelated production workflows. Only `create\_workflow\_from\_code` may be used for new workflows.

\- NEVER call `update\_workflow`, `archive\_workflow`, `unpublish\_workflow`, `restore\_workflow\_version`, `move\_workflows\_to\_folder`, or any other write against a workflow ID that was not created in this session. Treat every other workflow ID as read-only.

\- Creating a draft is not permission to publish it; a human publishes in the UI.



\## Don't commit

\- `workflows/telegram-smoke.workflow.ts` (untracked leftover; everything else of concern is in `.gitignore`).



