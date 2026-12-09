#!/bin/sh
# bridgeu-db-init: bring this instance's BridgEU database up to the checkout,
# in one transaction. Run by `devctl up`, `devctl seed` and `devctl migrate`.
#
#   1. the graph ingester's migrations (graph.*, what the DA pipeline reads)
#   2. BridgEU's own migrations, bridg-eu/db/*.sql, in number order, as in
#      production
#   3. the logins production has beside the owner (logins.sql)
#   4. a record of each migration file applied, and its hash, in
#      devenv.schema_migrations, which `devctl migrate --check` compares the
#      checkout against
#
# Every migration is idempotent and preserves rows, so all of them are applied
# each time. The ingester also records its own migrations in
# graph.schema_migrations; this record is the devenv's, covering both sets.
set -eu

set -- /graph-migrations/*.sql /schema/*.sql
record=$(mktemp)
{
  echo "CREATE SCHEMA IF NOT EXISTS devenv;"
  echo "CREATE TABLE IF NOT EXISTS devenv.schema_migrations ("
  echo "  name TEXT PRIMARY KEY, sha256 TEXT NOT NULL,"
  echo "  applied_at TIMESTAMPTZ NOT NULL DEFAULT now());"
  for file in "$@"; do
    case $file in
      /graph-migrations/*) name=graph/${file##*/} ;;
      *) name=db/${file##*/} ;;
    esac
    sha=$(sha256sum "$file" | cut -d' ' -f1)
    echo "INSERT INTO devenv.schema_migrations (name, sha256) VALUES ('$name', '$sha')"
    echo "  ON CONFLICT (name) DO UPDATE SET sha256 = EXCLUDED.sha256, applied_at = now();"
  done
} >"$record"

# shellcheck disable=SC2046 # one --file= per migration, word-split on purpose
exec psql -X --set=ON_ERROR_STOP=1 --single-transaction --quiet \
  --dbname='postgresql://bridgeu:bridgeu@bridgeu-postgres:5432/bridgeu?sslmode=disable' \
  --command='SET client_min_messages = warning' \
  $(printf -- '--file=%s ' "$@") --file=/db-init/logins.sql --file="$record"
