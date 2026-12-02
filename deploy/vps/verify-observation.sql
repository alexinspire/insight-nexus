-- verify-observation.sql — read-only 48-hour observation queries for the VPS.
--
-- Run on the VPS host, against the same database the agent-service uses
-- (POSTGRES_DSN is already exported there; this script never reads it, psql
-- does). From the repo checkout:
--
--   psql "$POSTGRES_DSN" -v ON_ERROR_STOP=1 \
--        -f deploy/vps/verify-observation.sql
--
-- Every statement is a SELECT. Nothing here writes. If you want the server to
-- enforce that as well, prefix the run with a read-only default:
--
--   psql "$POSTGRES_DSN" \
--        -c 'SET default_transaction_read_only = on' \
--        -f deploy/vps/verify-observation.sql
--
-- Replace the two window literals ('2026-12-02T16:00:00Z' and
-- '2026-12-04T16:00:00Z') with the observation start and end actually
-- recorded at migration time. Those two values are 2026-12-03 00:00 +08
-- through 2026-12-05 00:00 +08 in UTC; docs/vps-observation.md explains why
-- the recorded start may be ~40 minutes earlier than the rounded statement.
--
-- Thresholds (same constants as deploy/vps/verify_observation.py):
--   heartbeat count      >= 180 of 192 expected (48 h at one beat per 15 min)
--   largest heartbeat gap <= 35 min (one missed beat is 30 min, +5 min jitter)
--   newest heartbeat age  <= 20 min before the window end
--   run_failures count    = 1 (the pre-window baseline)

-- 1. Heartbeat count in the window.
--    starts_with() instead of LIKE: '_' is a wildcard, and this must match
--    only 'heartbeat:<ms>' rows.
SELECT count(*) AS heartbeat_count
FROM public.run_ledger
WHERE starts_with(run_id, 'heartbeat:')
  AND created_at >= '2026-12-02T16:00:00Z'::timestamptz
  AND created_at <= '2026-12-04T16:00:00Z'::timestamptz;

-- 2. Largest gap between consecutive heartbeats, via a window function.
--    The newest beat has previous_at IS NULL and is excluded so it cannot
--    produce a fake zero-length gap row. max_gap_min is the number that the
--    35-minute threshold applies to.
WITH beats AS (
    SELECT created_at,
           lag(created_at) OVER (ORDER BY created_at) AS previous_at
    FROM public.run_ledger
    WHERE starts_with(run_id, 'heartbeat:')
      AND created_at >= '2026-12-02T16:00:00Z'::timestamptz
      AND created_at <= '2026-12-04T16:00:00Z'::timestamptz
)
SELECT count(*) FILTER (WHERE previous_at IS NOT NULL) AS gap_count,
       max(created_at - previous_at) AS max_gap,
       round(
           extract(epoch FROM max(created_at - previous_at)) / 60.0, 1
       ) AS max_gap_min
FROM beats;

-- 2b. The ten largest gaps, newest end first in the sort. Use this to place
--     a hole in time when 2 says the 35-minute threshold was crossed.
WITH beats AS (
    SELECT created_at,
           lag(created_at) OVER (ORDER BY created_at) AS previous_at
    FROM public.run_ledger
    WHERE starts_with(run_id, 'heartbeat:')
      AND created_at >= '2026-12-02T16:00:00Z'::timestamptz
      AND created_at <= '2026-12-04T16:00:00Z'::timestamptz
)
SELECT created_at AS gap_ends_at,
       created_at - previous_at AS gap,
       round(extract(epoch FROM (created_at - previous_at)) / 60.0, 1)
           AS gap_min
FROM beats
WHERE previous_at IS NOT NULL
ORDER BY gap DESC
LIMIT 10;

-- 3. Newest heartbeat age, both at the recorded window end (what the script
--    asserts) and at now() (what a late manual run sees).
SELECT max(created_at) AS newest_at,
       round(
           extract(epoch FROM (
               '2026-12-04T16:00:00Z'::timestamptz - max(created_at)
           )) / 60.0, 1
       ) AS newest_age_min_at_until,
       round(
           extract(epoch FROM (now() - max(created_at))) / 60.0, 1
       ) AS newest_age_min_now
FROM public.run_ledger
WHERE starts_with(run_id, 'heartbeat:')
  AND created_at >= '2026-12-02T16:00:00Z'::timestamptz
  AND created_at <= '2026-12-04T16:00:00Z'::timestamptz;

-- 4. run_failures count: must be exactly 1. Total table, not windowed: the
--    baseline is one row written before the window opened, so any extra row
--    is new. The second statement lists every row when the count is off so
--    the baseline can be told from the new one by eye.
SELECT count(*) AS run_failures_count
FROM public.run_failures;

SELECT id, created_at, run_id
FROM public.run_failures
ORDER BY id;
