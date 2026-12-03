# VPS agent-service unit

`agent-service.service` here is a faithful copy of the live unit at
`/etc/systemd/system/agent-service.service` on the VPS (read with
`systemctl cat`; there are no drop-ins). That file is untracked, so this is the
only record of how the service actually runs once the laptop is decommissioned.

Key facts, in the order they bite:

* It is a **system** unit (`/etc/systemd/system`, `WantedBy=multi-user.target`),
  not the systemd *user* unit in `deploy/agent-service.service`.
* It runs as **root**: unlike the user unit there is no `User=`/`Group=`, and
  `WorkingDirectory`/`EnvironmentFile` are under `/root/insight-nexus`.
* It binds `${BIND_HOST}`, expanded by systemd from
  `/root/insight-nexus/.env`. That value is the **docker0 / host-gateway**
  address — the one `host.docker.internal` resolves to inside n8n's containers.
  Port 8000 stays literal.
* It must **never** bind all interfaces: this host has no firewall. Binding
  `${BIND_HOST}` is the access control.
* Only the bind host was changed from the live file. No hardening (`User=`,
  `ProtectSystem=`, …) has been added; that is deferred on purpose, so this copy
  still describes today's runtime.

`install.sh` installs the copy: it refuses to run without root (except
`--dry-run`), requires the repo `.env` to contain a non-empty `BIND_HOST`, then
does `install -m 0644`, `systemctl daemon-reload`, and
`systemctl enable --now agent-service.service`. Safe to re-run.

## Install — POST-WINDOW ONLY

The VPS runtime must not change during the 48-hour observation window. Do this
only after the window closes and the laptop decision is made; it needs downtime.

1. Find the docker0 host-gateway address (the same address
   `host.docker.internal` resolves to inside the n8n container):

       ip -4 addr show docker0

2. Add it to the **untracked** env file — never to a tracked file:

       # in /root/insight-nexus/.env
       BIND_HOST=<address from step 1>

   Nothing appends this for you: `install.sh` refuses when it is missing rather
   than guessing an address.

3. Install (replaces the current hand-run process; expect a short outage):

       cd /root/insight-nexus
       sudo deploy/vps/install.sh

Preview first if unsure — `--dry-run` needs no root and changes nothing:

       deploy/vps/install.sh --dry-run

## Verify

    systemctl status agent-service.service
    systemctl show agent-service.service -p ExecStart -p EnvironmentFiles

Then, from the host:

    set -a; . /root/insight-nexus/.env; set +a
    curl -fsS "http://$BIND_HOST:8000/healthz"

`/healthz` only proves the process is listening; it lies about the model. A real
routing call is the actual check:

    curl -fsS -X POST "http://$BIND_HOST:8000/v1/route" \
      -H 'Content-Type: application/json' \
      -H 'Idempotency-Key: demo-run-1:1' \
      -d '{
        "run_id": "demo-run-1",
        "tenant": "demo",
        "agent_id": "triage",
        "step": 1,
        "messages": [{"role": "user", "content": "my invoice is wrong"}],
        "deadline_ms": 20000
      }'

Expect `{"route": "...", "latency_ms": ..., "run_id": "demo-run-1", ...}`. An
`Idempotency-Key` that does not equal `run_id:step` is a 400; an unknown field is
a 422.

## Deferred hardening (after decommission, not now)

The service runs as root only because the checkout, venv, and `.env` live under
`/root`, which a dedicated user cannot read. The fix is a unit change plus a
move, so it is deliberately out of scope for this PR:

1. Move the checkout (or at least `.env`) to a path the service user can read,
   e.g. `/srv/insight-nexus` (or `/opt/insight-nexus`), and set ownership.
2. Add `User=insight` / `Group=insight` and the usual sandboxing
   (`ProtectSystem=strict`, `ProtectHome=`, `PrivateTmp=`, `NoNewPrivileges=`).
3. Re-verify the docker0 binding still works from a container, then remove the
   root unit.

Until then, the faithful copy above is the truth: root, `/root/insight-nexus`,
single non-wildcard bind address on port 8000.
