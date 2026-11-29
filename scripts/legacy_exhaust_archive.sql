-- Reversibly archive legacy agent/tool exhaust out of active retrieval (cognovis/open-brain#37).
--
-- Archived rows keep every column, updated_at included; they get metadata.status =
-- 'archived' plus a metadata.archive record (operation, archived_at, reason,
-- had_status, previous_status, backup_sha256, restore_receipt, receipt_sha256), and one
-- memory_lifecycle_actions row (action 'archive') per memory as the audit trail.
-- scripts/legacy_exhaust_restore.sql reverses one operation exactly.
--
-- Selection: the legacy hook/ingest types below, created before :cutoff, not already
-- archived, superseded or carrying a metadata.archive record, never canonical
-- (stability or metadata.canonical_entity) or critical, and never a promotion source.
--
-- Dry run (read-only, prints the count per type):
--   psql -X -v ON_ERROR_STOP=1 -v cutoff=2026-10-31T00:00:00Z -v apply=false -f scripts/legacy_exhaust_archive.sql
-- Apply (one transaction; aborts unless exactly :expected rows match) only through
-- scripts/legacy_exhaust_archive.sh: it verifies the full pg_dump (custom format) and
-- the ADR-0003 round-trip receipt (ok, every count restored, no hash mismatch) on the
-- host before it passes their SHA-256 digests and the receipt path here. This script
-- refuses to apply without those three values:
--   scripts/legacy_exhaust_archive.sh --cutoff 2026-10-31T00:00:00Z --apply --expected <dry-run total> \
--     --dump <pg_dump -Fc file> --receipt <verify_round_trip JSON> -- <psql command>
-- Optional: -v operation=<name> (default open-brain-37-legacy-exhaust).

\set ON_ERROR_STOP on

\if :{?operation}
\else
\set operation open-brain-37-legacy-exhaust
\endif

BEGIN;

CREATE TEMP TABLE legacy_exhaust_candidates ON COMMIT DROP AS
SELECT m.id, m.type
FROM memories m
WHERE m.type IN ('discovery', 'debrief', 'change', 'feature', 'bugfix', 'refactor')
  AND m.created_at < :'cutoff'::timestamptz
  AND COALESCE(m.metadata->>'status', '') <> 'archived'
  AND NOT (COALESCE(m.metadata, '{}'::jsonb) ? 'archive')
  AND m.metadata->>'canonical_entity' IS DISTINCT FROM 'true'
  AND m.metadata #>> '{session_knowledge_migration,superseded_by_operation}' IS NULL
  AND m.stability IS DISTINCT FROM 'canonical'
  AND m.importance <> 'critical'
  AND NOT EXISTS (SELECT 1 FROM memory_promotion_events e WHERE e.memory_id = m.id)
  AND NOT EXISTS (
    SELECT 1 FROM memory_lifecycle_actions a
    WHERE a.memory_id = m.id AND a.policy_version = :'operation'
  );

SELECT type, count(*) AS candidates FROM legacy_exhaust_candidates GROUP BY type ORDER BY 2 DESC;
SELECT count(*) AS candidates_total FROM legacy_exhaust_candidates;

\if :apply

\if :{?backup_sha256}
\else
\set backup_sha256 ''
\endif
\if :{?restore_receipt}
\else
\set restore_receipt ''
\endif
\if :{?receipt_sha256}
\else
\set receipt_sha256 ''
\endif

SELECT set_config('open_brain.expected', :'expected', true),
       set_config('open_brain.operation', :'operation', true),
       set_config('open_brain.backup_sha256', :'backup_sha256', true),
       set_config('open_brain.restore_receipt', :'restore_receipt', true),
       set_config('open_brain.receipt_sha256', :'receipt_sha256', true);

DO $$
DECLARE
  found integer;
BEGIN
  IF current_setting('open_brain.backup_sha256') !~ '^[0-9a-f]{64}$'
     OR current_setting('open_brain.receipt_sha256') !~ '^[0-9a-f]{64}$'
     OR btrim(current_setting('open_brain.restore_receipt')) = '' THEN
    RAISE EXCEPTION 'legacy exhaust archive: apply needs backup_sha256, restore_receipt and receipt_sha256 from scripts/legacy_exhaust_archive.sh; nothing changed';
  END IF;
  SELECT count(*) INTO found FROM legacy_exhaust_candidates;
  IF found <> current_setting('open_brain.expected')::integer THEN
    RAISE EXCEPTION 'legacy exhaust archive: expected % rows, found %; nothing changed',
      current_setting('open_brain.expected'), found;
  END IF;
END
$$;

INSERT INTO memory_lifecycle_actions (memory_id, policy_version, action, reason, state, resolution_note)
SELECT c.id, :'operation', 'archive',
       'legacy agent/tool exhaust archived out of active retrieval (cognovis/open-brain#37)',
       'resolved', 'archived; backup sha256 ' || :'backup_sha256' || ', restore receipt '
         || :'restore_receipt' || ' (sha256 ' || :'receipt_sha256'
         || '); reverse with scripts/legacy_exhaust_restore.sql'
FROM legacy_exhaust_candidates c;

UPDATE memories m
SET metadata = COALESCE(m.metadata, '{}'::jsonb) || jsonb_build_object(
      'status', 'archived',
      'archive', jsonb_build_object(
        'operation', :'operation',
        'archived_at', now(),
        'reason', 'legacy agent/tool exhaust (cognovis/open-brain#37)',
        'had_status', COALESCE(m.metadata, '{}'::jsonb) ? 'status',
        'previous_status', m.metadata->'status',
        'backup_sha256', :'backup_sha256',
        'restore_receipt', :'restore_receipt',
        'receipt_sha256', :'receipt_sha256'
      )
    )
FROM legacy_exhaust_candidates c
WHERE m.id = c.id;

DO $$
DECLARE
  archived integer;
BEGIN
  SELECT count(*) INTO archived FROM memories
  WHERE metadata->>'status' = 'archived'
    AND metadata #>> '{archive,operation}' = current_setting('open_brain.operation')
    AND (metadata #>> '{archive,archived_at}')::timestamptz = now();
  IF archived <> current_setting('open_brain.expected')::integer THEN
    RAISE EXCEPTION 'legacy exhaust archive: archived % rows, expected %; rolled back',
      archived, current_setting('open_brain.expected');
  END IF;
END
$$;

COMMIT;

\else

ROLLBACK;

\endif
