#!/bin/bash
set -eu
: "${DAGU_HOME:=/var/lib/dagu}"
export DAGU_HOME
# Upstream derives these from DAGU_HOME, but pinning them keeps a future
# default change from writing persistent state to the container layer.
export DAGU_DATA_DIR="$DAGU_HOME/data"
export DAGU_DAGS_DIR="$DAGU_HOME/dags"
export DAGU_PROJECTS_DIR="$DAGU_HOME/projects"
export DAGU_LOG_DIR="$DAGU_HOME/logs"
export DAGU_ARTIFACT_DIR="$DAGU_HOME/data/artifacts"
export DAGU_DAG_STATE_DIR="$DAGU_HOME/data/dag-state"
export DAGU_DAG_RUNS_DIR="$DAGU_HOME/data/dag-runs"
export DAGU_DAG_RUN_WORK_DIR="$DAGU_HOME/data/dag-run-work"
export DAGU_SUSPEND_FLAGS_DIR="$DAGU_HOME/data/suspend"
export DAGU_ADMIN_LOG_DIR="$DAGU_HOME/logs/admin"
export DAGU_EVENT_STORE_DIR="$DAGU_HOME/logs/admin/events"
export DAGU_BASE_CONFIG="$DAGU_HOME/base.yaml"
export DAGU_CALENDARS_DIR="$DAGU_HOME/calendars"
export DAGU_QUEUE_DIR="$DAGU_HOME/data/queue"
export DAGU_PROC_DIR="$DAGU_HOME/data/proc"
export DAGU_SERVICE_REGISTRY_DIR="$DAGU_HOME/data/service-registry"
export DAGU_USERS_DIR="$DAGU_HOME/data/users"
export DAGU_CONTEXTS_DIR="$DAGU_HOME/data/contexts"
export DAGU_WORKSPACES_DIR="$DAGU_HOME/data/workspaces"
mkdir -p "$DAGU_HOME"
if [ -n "$(ls -A "$DAGU_HOME")" ]; then
    echo "DAGU_HOME must be empty before mounting. Import old data after mounting." >&2
    exit 1
fi
chmod 000 "$DAGU_HOME"
PGPASSWORD="$(< "$PGPASSWORD_FILE")" /usr/bin/python3 /opt/dagu-postgres/pgfs.py "$DAGU_HOME" &
adapter=$!
for ((i=0; i<600; i++)); do
    findmnt -rn -t fuse -S dagu-postgres -M "$DAGU_HOME" >/dev/null && break
    kill -0 "$adapter" || exit 1
    sleep 0.1
done
findmnt -rn -t fuse -S dagu-postgres -M "$DAGU_HOME" >/dev/null || exit 1
chown "$PUID:$PGID" "$DAGU_HOME"
# sudo -H in the upstream entrypoint resolves HOME from passwd.
# Keep user-scoped CLI settings and caches on the same database mount.
user_home="$DAGU_HOME/.user-home"
if [ -L "$user_home" ]; then
    echo "The Dagu user home must be a directory on the database mount" >&2
    exit 1
fi
install -d -m 700 -o "$PUID" -g "$PGID" "$user_home"
usermod -d "$user_home" dagu
cd "$user_home"
unset PGHOST PGPORT PGDATABASE PGUSER PGPASSWORD_FILE
setpriv --bounding-set=-sys_admin /entrypoint.sh "$@" &
app=$!
stop() {
    kill -TERM "$app" 2>/dev/null || true
    wait "$app" || true
    cd /
    fusermount -u "$DAGU_HOME" || kill -TERM "$adapter" 2>/dev/null || true
    wait "$adapter" || true
}
trap 'stop; exit 143' TERM INT
set +e
ended=
wait -n -p ended "$app" "$adapter"
result=$?
if [ "$ended" = "$adapter" ]; then result=1; fi
stop
exit "$result"
