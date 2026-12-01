# agent-service runbook

FastAPI triage router on `:8000` under the **systemd user** manager
(`deploy/agent-service.service`); env from `insight-nexus/.env` via `EnvironmentFile=`.
On failure it restarts up to 5 times in 60s, then goes `failed` — visible in `systemctl --user status`, not flapping silently.

## Install

    ./deploy/install.sh

Requires `.env` (copy `.env.example`) and `.venv/bin/uvicorn`; the unit pins
`%h/insight-nexus`, so the checkout must live at `~/insight-nexus`. Safe to
re-run.

Lingering keeps it alive after logout (once per user, may need auth):

    sudo loginctl enable-linger $USER

## Verify

    systemctl --user status agent-service.service
    curl -fsS http://127.0.0.1:8000/healthz

## Logs

    journalctl --user -u agent-service.service -f   # tail (add -n 200 for history)

## Restart / stop

    systemctl --user restart agent-service.service
    systemctl --user stop agent-service.service

After editing the unit file: `systemctl --user daemon-reload` (or re-run install).

## Uninstall

    systemctl --user disable --now agent-service.service
    rm -f ~/.config/systemd/user/agent-service.service
    systemctl --user daemon-reload
