#!/bin/sh
set -eu
export DAGU_DB_INIT_PASSWORD="${POSTGRES_PASSWORD:?}"
psql -v ON_ERROR_STOP=1 --username postgres --dbname dagu <<'SQL'
\getenv app_password DAGU_DB_INIT_PASSWORD
BEGIN;
CREATE ROLE dagu_app LOGIN PASSWORD :'app_password';
ALTER DATABASE dagu OWNER TO dagu_app;
ALTER ROLE postgres PASSWORD NULL;
COMMIT;
SQL
mkdir -p "$PGDATA/dagu-capacity"
echo initialized > "$PGDATA/dagu-ready"
