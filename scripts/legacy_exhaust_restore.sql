-- Reverse one legacy exhaust archive operation (cognovis/open-brain#37).
--
-- Restores metadata.status to the value recorded in metadata.archive.previous_status
-- when metadata.archive.had_status is true (or removes it when the row had no status),
-- drops metadata.archive, leaves updated_at as it was, and appends the restore to the
-- operation's memory_lifecycle_actions notes, which keep the backup and receipt
-- evidence of the archive. Rows archived by anything else are untouched.
--
-- Dry run (read-only):
--   psql -X -v ON_ERROR_STOP=1 -v apply=false -f scripts/legacy_exhaust_restore.sql
-- Apply (one transaction; aborts unless exactly :expected rows match):
--   psql -X -v ON_ERROR_STOP=1 -v apply=true -v expected=<dry-run total> -f scripts/legacy_exhaust_restore.sql
-- Optional: -v operation=<name> (default open-brain-37-legacy-exhaust).

\set ON_ERROR_STOP on

\if :{?operation}
\else
\set operation open-brain-37-legacy-exhaust
\endif

BEGIN;

CREATE TEMP TABLE legacy_exhaust_restore_targets ON COMMIT DROP AS
SELECT m.id
FROM memories m
WHERE m.metadata->>'status' = 'archived'
  AND m.metadata #>> '{archive,operation}' = :'operation';

SELECT count(*) AS restore_total FROM legacy_exhaust_restore_targets;

\if :apply

SELECT set_config('open_brain.expected', :'expected', true);

DO $$
DECLARE
  found integer;
BEGIN
  SELECT count(*) INTO found FROM legacy_exhaust_restore_targets;
  IF found <> current_setting('open_brain.expected')::integer THEN
    RAISE EXCEPTION 'legacy exhaust restore: expected % rows, found %; nothing changed',
      current_setting('open_brain.expected'), found;
  END IF;
END
$$;

UPDATE memories m
SET metadata = (m.metadata - 'archive' - 'status')
      || CASE
           WHEN (m.metadata #>> '{archive,had_status}')::boolean
           THEN jsonb_build_object('status', m.metadata #> '{archive,previous_status}')
           ELSE '{}'::jsonb
         END
FROM legacy_exhaust_restore_targets t
WHERE m.id = t.id;

UPDATE memory_lifecycle_actions a
SET resolution_note = COALESCE(a.resolution_note || '; ', '')
      || 'restored ' || now()::text || ' by scripts/legacy_exhaust_restore.sql',
    updated_at = now()
FROM legacy_exhaust_restore_targets t
WHERE a.memory_id = t.id AND a.policy_version = :'operation';

COMMIT;

\else

ROLLBACK;

\endif
