#!/usr/bin/env bash
# Run services locally without Docker (needs Postgres 16 + pgvector and Redis on localhost).
#
#   scripts/run_local.sh start                      every service
#   scripts/run_local.sh start retrieval tools      only these (names below); the build guide starts what
#                                                   each step has built so far
#   scripts/run_local.sh stop                       stop everything this script started
#
# start skips services that are already running; to load changed code, run stop first.
#
# Names: retrieval tools websearch ingestion ingestion-worker obs-writer orchestrator orchestrator-stub gateway
# Logs: .run/<name>.log
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUN="$ROOT/.run"; mkdir -p "$RUN"
export REDIS_URL=${REDIS_URL:-redis://localhost:6379/0} CORPUS_ROOT=${CORPUS_ROOT:-$HOME/research-data}
export LLM_PROVIDER=${LLM_PROVIDER:-fake} WEB_FIXTURES=${WEB_FIXTURES:-$ROOT/tests/fixtures/web}
export ORCHESTRATOR_URL=http://localhost:8100 RETRIEVAL_URL=http://localhost:8200 TOOLS_URL=http://localhost:8300 \
       INGESTION_URL=http://localhost:8400 WEBSEARCH_URL=http://localhost:8500 GATEWAY_URL=http://localhost:8000
PG=${PGHOSTPORT:-localhost:5432}/research
ALL="retrieval tools websearch ingestion ingestion-worker obs-writer orchestrator gateway"

running_pid() {  # dir pattern -> pid of this project's process, found even if .run/<name>.pid is out of date
  local p cwd want
  want=$(cd "$ROOT/services/$1" && pwd -P)
  for p in $(pgrep -f -- "$2" || true); do
    cwd=$(readlink "/proc/$p/cwd" 2>/dev/null || lsof -a -p "$p" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' || true)
    if [ "$cwd" = "$want" ]; then echo "$p"; return; fi
  done
}
skip_running() {  # name dir pattern: true if already running (and saves its pid, so stop finds it)
  local pid; pid=$(running_pid "$2" "$3")
  [ -n "$pid" ] || return 1
  echo "$pid" > "$RUN/$1.pid"; echo "$1 is already running (pid $pid), skipped"
}
port_in_use() { local rc=0; curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$1/" || rc=$?; [ "$rc" -ne 7 ]; }  # 7: refused

svc() {  # name dir role port
  local name=$1 dir=$2 role=$3 port=$4
  if skip_running "$name" "$dir" "uvicorn app.main:app .*--port $port"; then echo "$port" > "$RUN/$name.port"; return; fi
  if port_in_use "$port"; then echo "cannot start $name: port $port is used by another process" >&2; exit 1; fi
  ( cd "$ROOT/services/$dir"; DATABASE_URL="postgresql://$role:$role@$PG" SERVICE_NAME=$name \
      nohup python3 -m uvicorn app.main:app --host 127.0.0.1 --port "$port" > "$RUN/$name.log" 2>&1 & echo $! > "$RUN/$name.pid" )
  echo "$port" > "$RUN/$name.port"
}
worker() { # name dir role module
  if skip_running "$1" "$2" "python3? -m $4( |\$)"; then return; fi
  ( cd "$ROOT/services/$2"; DATABASE_URL="postgresql://$3:$3@$PG" SERVICE_NAME=$1 \
      nohup python3 -m "$4" > "$RUN/$1.log" 2>&1 & echo $! > "$RUN/$1.pid" )
}
start_one() {
  case "$1" in
    retrieval)         svc retrieval retrieval ra_retrieval 8200 ;;
    tools)             svc tools tools ra_retrieval 8300 ;;
    websearch)         svc websearch websearch ra_websearch 8500 ;;
    ingestion)         svc ingestion ingestion ra_ingestion 8400 ;;
    orchestrator)      svc orchestrator orchestrator ra_orchestrator 8100 ;;
    orchestrator-stub) svc orchestrator-stub orchestrator_stub ra_orchestrator 8100 ;;
    gateway)           svc gateway gateway ra_gateway 8000 ;;
    ingestion-worker)  worker ingestion-worker ingestion ra_ingestion app.worker ;;
    obs-writer)        worker obs-writer obs_writer ra_obs_writer app.main ;;
    *) echo "unknown service: $1" >&2; exit 2 ;;
  esac
}

case "${1:-start}" in
  start)
    shift || true
    names=${*:-$ALL}
    for n in $names; do start_one "$n"; done
    for f in "$RUN"/*.port; do
      [ -f "$f" ] || continue; p=$(cat "$f")
      for i in $(seq 1 60); do curl -sf "http://127.0.0.1:$p/healthz" >/dev/null && break; sleep 0.5; done
      curl -sf "http://127.0.0.1:$p/healthz" >/dev/null || { echo "$(basename "$f" .port) did not start; see $RUN/$(basename "$f" .port).log" >&2; exit 1; }
    done
    echo "running: $names (logs in $RUN)" ;;
  stop)
    for f in "$RUN"/*.pid; do [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null || true; done
    for f in "$RUN"/*.pid; do  # wait for graceful shutdown so ports are free for the next start
      [ -f "$f" ] || continue; for i in $(seq 1 20); do kill -0 "$(cat "$f")" 2>/dev/null || break; sleep 0.3; done; rm -f "$f"
    done
    rm -f "$RUN"/*.port
    echo stopped ;;
  *) echo "usage: $0 start [names...] | stop" >&2; exit 2 ;;
esac