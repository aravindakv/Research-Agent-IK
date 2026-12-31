#!/usr/bin/env bash
# Apply db/migrations to a local (non-Docker) Postgres 16 with pgvector, as superuser `ra`.
#   createuser -s ra --pwprompt   (password: ra)   &&   createdb -O ra research
set -euo pipefail
DSN=${DSN:-postgresql://ra:ra@localhost:5432/research}
for f in "$(dirname "$0")"/../db/migrations/*.sql; do
  echo "applying $(basename "$f")"; psql "$DSN" -v ON_ERROR_STOP=1 -q -f "$f"
done
echo "All migrations applied successfully."