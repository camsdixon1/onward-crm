#!/bin/bash
# Integration test using a temporary socket-only cluster. No production DB connection.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
sandbox=$(mktemp -d /tmp/onward.XXXXXXXX)
export ONWARD_SOCKET="$sandbox" PGHOST="$sandbox" PGPORT=5432 PGDATABASE=onward PGUSER="$USER"
unset PGHOSTADDR PGSERVICE PGOPTIONS
trap 'pg_ctl -D "$sandbox/data" -m immediate stop >/dev/null 2>&1 || true; rm -rf "$sandbox"' EXIT
initdb -U "$USER" -D "$sandbox/data" -A trust -E UTF8 --locale=C >/dev/null
pg_ctl -D "$sandbox/data" -l "$sandbox/log" -o "-k $sandbox -h '' -p 5432" -w start
createdb onward
for file in prisma/migrations/*/migration.sql; do
  psql -Xq -v ON_ERROR_STOP=1 -f "$file"
done
psql -Xq -v ON_ERROR_STOP=1 <<'SQL'
INSERT INTO "User"(id,email,"updatedAt") VALUES ('owner','owner@example.invalid',now());
INSERT INTO "Workspace"(id,name,slug,"updatedAt") VALUES ('test','Test','test',now());
INSERT INTO "UserWorkspace"(id,"workspaceId","userId",role) VALUES ('member','test','owner','owner');
SQL
uv run etl/import_relay.py --relay "${1:-$HOME/customer-crm}" --workspace test --owner owner --apply
uv run --no-project --with 'psycopg[binary]==3.3.11' python etl/test_import.py "$@"
