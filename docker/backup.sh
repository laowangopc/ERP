#!/bin/sh
# Nightly logical backup: PostgreSQL (pg_dump custom format) + uploaded originals.
# Run: docker compose -f docker/compose.yaml --profile backup run --rm backup
set -eu
umask 077
printf 'postgres:5432:erp:erp:%s\n' "$(cat /run/secrets/pg_password)" > "$PGPASSFILE"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
target=/backups/$stamp
mkdir -p "$target"
pg_dump --format=custom --compress=6 --file="$target/erp.dump"
tar -C /data -czf "$target/data.tgz" .
( cd "$target" && sha256sum erp.dump data.tgz > SHA256SUMS )
# Verify the dump is readable before pruning older copies.
pg_restore --list "$target/erp.dump" > /dev/null
find /backups -mindepth 1 -maxdepth 1 -type d -mtime +"${KEEP_DAYS:-14}" -exec rm -rf {} +
echo "backup ok: $target"
