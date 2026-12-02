#!/bin/sh
# Run from the fork root after building dagu-fork:local.
set -eu
token=$(docker run --rm postgres:17-alpine cat /proc/sys/kernel/random/uuid)
export COMPOSE_PROJECT_NAME="dagu-pg-test-$token"
export DAGU_POSTGRES_PASSWORD="$token"
export DAGU_HTTP_PORT=0
compose() { docker compose -f deploy/postgres/compose.yaml "$@"; }
ready() {
    compose exec -T dagu sh -ec '
        for i in $(seq 1 90); do
            if curl -fsS --max-time 2 http://localhost:8080/api/v1/health >/dev/null 2>&1; then exit 0; fi
            sleep 1
        done
        exit 1'
}
query() { compose exec -T postgres psql -X -At -v ON_ERROR_STOP=1 -U postgres -d dagu -c "$1"; }
cleanup() {
    result=$?
    if [ "$result" -ne 0 ]; then compose logs --tail=60 dagu postgres || true; fi
    image=$(compose images -q dagu 2>/dev/null || true)
    compose down -v --remove-orphans || true
    if [ -n "$image" ]; then docker image rm "$image" >/dev/null 2>&1 || true; fi
    exit "$result"
}
trap cleanup EXIT

compose up -d --build
ready
compose exec -T -u dagu dagu /usr/bin/python3 /opt/dagu-postgres/check_storage.py
compose exec -T -u dagu dagu sh -ec '
    mkdir -p "$DAGU_HOME/dags"
    printf "%s\n" "steps:" "  - name: persistence" "    command: echo stored-in-postgres" > "$DAGU_HOME/dags/pg-check.yaml"
    dagu start "$DAGU_HOME/dags/pg-check.yaml"'
# A start through the running server returns before the run finishes.
run_id=
for _ in $(seq 1 90); do
    run_id=$(query "SELECT run_id FROM dagu_storage.completed_attempts WHERE dag_name='pg-check' LIMIT 1")
    [ -n "$run_id" ] && break
    sleep 1
done
test -n "$run_id"
sample_id=
for _ in $(seq 1 90); do
    sample_id=$(query 'SELECT min(id) FROM dagu_storage.resource_sample')
    [ -n "$sample_id" ] && break
    sleep 1
done
test -n "$sample_id"
compose down
compose up -d
ready
compose exec -T -u dagu dagu dagu status --run-id "$run_id" pg-check
test "$(query "SELECT count(*) FROM dagu_storage.resource_sample WHERE id=$sample_id")" = 1
test "$(query "SELECT count(*) FROM dagu_storage.run_logs WHERE path LIKE '%/pg-check/%.out' AND position('stored-in-postgres'::bytea IN dagu_storage.file_bytes(id,0,4096))>0")" = 1
echo "DAG, logs and resource history survived container recreation."
