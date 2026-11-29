#!/usr/bin/env bash
# Verify the backup evidence, then run scripts/legacy_exhaust_archive.sql (cognovis/open-brain#37).
#
# Dry run:
#   scripts/legacy_exhaust_archive.sh --cutoff <timestamptz> -- <psql command>
# Apply, after the full pg_dump (-Fc) and its ADR-0003 round-trip receipt exist:
#   scripts/legacy_exhaust_archive.sh --cutoff <timestamptz> --apply --expected <dry-run total> \
#     --dump <pg_dump -Fc file> --receipt <verify_round_trip JSON> [--operation <name>] -- <psql command>
# On CT 116 the psql command is: docker exec -i elysium-postgres psql -X -U open_brain -d open_brain
# and PG_RESTORE="docker exec -i elysium-postgres pg_restore" (default: pg_restore).
#
# Apply refuses unless pg_restore reads the whole dump as a custom-format archive that
# holds the data of memories, sessions, memory_relationships and memory_indexes, and the
# receipt reports ok with every expected memory, session, relationship, index and
# canonical entity restored and no record mismatch. content_hash_mismatches stays
# informational, as ADR-0003 says. The SQL records both SHA-256 digests and the receipt path.
set -euo pipefail

sql="$(cd "$(dirname "$0")" && pwd)/legacy_exhaust_archive.sql"
cutoff="" apply=false expected="" dump="" receipt="" operation=""
while (($#)); do
  case "$1" in
    --cutoff) cutoff=$2; shift 2 ;;
    --apply) apply=true; shift ;;
    --expected) expected=$2; shift 2 ;;
    --dump) dump=$2; shift 2 ;;
    --receipt) receipt=$2; shift 2 ;;
    --operation) operation=$2; shift 2 ;;
    --) shift; break ;;
    *) echo "legacy_exhaust_archive.sh: unknown argument $1" >&2; exit 2 ;;
  esac
done
if (($# == 0)) || [[ -z $cutoff ]]; then
  echo "legacy_exhaust_archive.sh: needs --cutoff and a psql command after --" >&2
  exit 2
fi

digest() {
  if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1
}

vars=(-v ON_ERROR_STOP=1 -v "cutoff=$cutoff" -v "apply=$apply")
if [[ -n $operation ]]; then vars+=(-v "operation=$operation"); fi

if [[ $apply == true ]]; then
  if [[ -z $expected || -z $dump || -z $receipt ]]; then
    echo "legacy_exhaust_archive.sh: --apply needs --expected, --dump and --receipt" >&2
    exit 2
  fi
  if [[ ! -s $dump || $(head -c 5 "$dump") != PGDMP ]]; then
    echo "legacy_exhaust_archive.sh: $dump is not a non-empty pg_dump custom-format archive" >&2
    exit 3
  fi
  read -r -a pg_restore <<< "${PG_RESTORE:-pg_restore}"
  if ! toc=$("${pg_restore[@]}" --list < "$dump") || ! "${pg_restore[@]}" --file=/dev/null < "$dump"; then
    echo "legacy_exhaust_archive.sh: pg_restore cannot read all of $dump" >&2
    exit 3
  fi
  for table in memories sessions memory_relationships memory_indexes; do
    if ! grep -Eq "TABLE DATA public $table " <<< "$toc"; then
      echo "legacy_exhaust_archive.sh: $dump holds no data for table $table" >&2
      exit 3
    fi
  done
  python3 -I -c '
import json, sys
try:
    receipt = json.load(open(sys.argv[1]))
except (OSError, ValueError) as exc:
    sys.exit(f"legacy_exhaust_archive.sh: unreadable restore receipt: {exc}")
sections = ("memories", "sessions", "relationships", "indexes", "canonical_entities")
problems = [] if receipt.get("ok") is True else ["ok is not true"]
for name in sections:
    section = receipt.get(name)
    if not isinstance(section, dict) or section.get("expected") != section.get("restored"):
        problems.append(f"{name} not fully restored")
        continue
    for key in ("record_hash_mismatches", "missing", "extra", "record_mismatches"):
        if section.get(key):
            problems.append(f"{name}.{key} is not empty")
if problems:
    sys.exit("legacy_exhaust_archive.sh: restore receipt is not a verified round trip: " + "; ".join(problems))
' "$receipt" || exit 3
  vars+=(-v "expected=$expected" -v "backup_sha256=$(digest "$dump")"
         -v "restore_receipt=$receipt" -v "receipt_sha256=$(digest "$receipt")")
fi

"$@" "${vars[@]}" -f - < "$sql"
