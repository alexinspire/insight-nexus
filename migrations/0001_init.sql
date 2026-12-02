-- 0001_init.sql — bootstrap schema for the insight-nexus Postgres database.
--
-- Idempotent DDL only: every statement is safe to re-run against a database
-- that already holds these tables (the dev instance does). No seeds, no data
-- migrations.
--
-- Sources:
--   run_ledger      Appendix F.6 (shape verified against the live n8n DB)
--   run_idempotency Appendix I.2 / tests/service/conftest.py
--   run_failures    Appendix H.4 + I.2 (shape verified against the live n8n DB)
--   spans           Appendix J.1 / service/spans.py ensure_schema (_DDL/_INDEXES)
--   app_config      key/value store for workflow configuration

CREATE TABLE IF NOT EXISTS public.run_ledger (
    id         bigserial PRIMARY KEY,
    run_id     text,
    route      text,
    latency_ms integer,
    status     text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.run_idempotency (
    idempotency_key text        PRIMARY KEY,
    response        jsonb       NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS run_idempotency_created_at_idx
    ON public.run_idempotency (created_at);

CREATE TABLE IF NOT EXISTS public.run_failures (
    id            bigserial PRIMARY KEY,
    run_id        text,
    workflow_id   text,
    workflow_name text,
    node_name     text,
    error_message text,
    error_stack   text,
    created_at    timestamptz DEFAULT now()
);

CREATE INDEX IF NOT EXISTS run_failures_run_id_idx
    ON public.run_failures (run_id);

CREATE TABLE IF NOT EXISTS public.spans (
    span_id            text PRIMARY KEY,
    trace_id           text NOT NULL,
    parent_span_id     text,
    name               text NOT NULL,
    kind               text NOT NULL,
    start_time         timestamptz NOT NULL,
    end_time           timestamptz NOT NULL,
    duration_ms        integer NOT NULL,
    status             text NOT NULL,
    status_description text,
    run_id             text,
    attributes         jsonb NOT NULL,
    events             jsonb NOT NULL,
    resource           jsonb NOT NULL,
    created_at         timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS spans_run_id_idx
    ON public.spans (run_id);

CREATE INDEX IF NOT EXISTS spans_trace_id_idx
    ON public.spans (trace_id);

CREATE INDEX IF NOT EXISTS spans_created_at_idx
    ON public.spans (created_at);

CREATE TABLE IF NOT EXISTS public.app_config (
    key   text PRIMARY KEY,
    value text NOT NULL
);
