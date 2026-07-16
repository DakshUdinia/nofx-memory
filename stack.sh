#!/usr/bin/env bash
# stack.sh — run the whole NOFX + memory stack from one terminal.
#
#   ./stack.sh start     start everything (backend, frontend, sidecar, proxy)
#   ./stack.sh stop      stop everything it started
#   ./stack.sh status    what's up, what's down
#   ./stack.sh logs      follow all logs live (Ctrl+C stops *watching*, not the stack)
#   ./stack.sh restart   stop + start
#
# Each process runs in the background with its own log under logs/stack/.
# The stack survives closing this terminal (nohup). For boot-time autostart
# use the systemd units in ops/ instead.

set -u

MEM_DIR="$(cd "$(dirname "$0")" && pwd)"
# derive the NOFX checkout from config.yaml's nofx_db (…/nofx/data/data.db),
# so bootstrap.sh's answer is the single source of truth; fall back to ~/nofx
NOFX_DB=$(grep -oP 'nofx_db:\s*"\K[^"]+' "$MEM_DIR/config.yaml" 2>/dev/null || true)
NOFX_DIR="${NOFX_DB:+$(dirname "$(dirname "$NOFX_DB")")}"
NOFX_DIR="${NOFX_DIR:-$HOME/nofx}"
RUN_DIR="$MEM_DIR/logs/stack"
mkdir -p "$RUN_DIR"

# name | working dir | command | port
SERVICES=(
  "backend|$NOFX_DIR|./nofx|8080"
  "frontend|$NOFX_DIR/web|npm run dev|3000"
  "sidecar|$MEM_DIR|.venv/bin/uvicorn sidecar.app:app --host 127.0.0.1 --port 8788|8788"
  "proxy|$MEM_DIR|.venv/bin/uvicorn proxy.app:app --host 127.0.0.1 --port 8787|8787"
)

port_pid() { ss -ltnp 2>/dev/null | grep ":$1 " | grep -oP 'pid=\K[0-9]+' | sort -u | head -1; }

start_one() {
  local name=$1 dir=$2 cmd=$3 port=$4
  if [[ -n "$(port_pid "$port")" ]]; then
    echo "  [skip]  $name — port $port already in use (pid $(port_pid "$port"))"
    return
  fi
  ( cd "$dir" && nohup $cmd >> "$RUN_DIR/$name.log" 2>&1 & echo $! > "$RUN_DIR/$name.pid" )
  # wait up to 15s for the port to come up
  for _ in $(seq 1 30); do
    [[ -n "$(port_pid "$port")" ]] && { echo "  [up]    $name — port $port (pid $(cat "$RUN_DIR/$name.pid"))"; return; }
    sleep 0.5
  done
  echo "  [FAIL]  $name — no listener on port $port after 15s; see $RUN_DIR/$name.log"
}

stop_one() {
  local name=$1 port=$4
  local pid=""
  [[ -f "$RUN_DIR/$name.pid" ]] && pid=$(cat "$RUN_DIR/$name.pid")
  # the pidfile may point at a wrapper; kill whatever actually holds the port too
  local holder; holder=$(port_pid "$port")
  if [[ -z "$pid" && -z "$holder" ]]; then
    echo "  [-]     $name — not running"
    return
  fi
  [[ -n "$pid" ]]    && kill "$pid" 2>/dev/null
  [[ -n "$holder" ]] && kill "$holder" 2>/dev/null
  sleep 1
  holder=$(port_pid "$port")
  [[ -n "$holder" ]] && kill -9 "$holder" 2>/dev/null
  rm -f "$RUN_DIR/$name.pid"
  echo "  [down]  $name"
}

status_one() {
  local name=$1 port=$4
  local holder; holder=$(port_pid "$port")
  if [[ -n "$holder" ]]; then
    echo "  [up]    $name — port $port (pid $holder)"
  else
    echo "  [down]  $name — port $port"
  fi
}

each() { local fn=$1; for svc in "${SERVICES[@]}"; do IFS='|' read -r n d c p <<< "$svc"; "$fn" "$n" "$d" "$c" "$p"; done; }

case "${1:-}" in
  start)
    echo "starting stack…"
    each start_one
    echo
    echo "open   http://localhost:3000        (NOFX UI)"
    echo "check  ./stack.sh status | ./stack.sh logs"
    ;;
  stop)
    echo "stopping stack…"
    each stop_one
    ;;
  restart)
    "$0" stop; echo; "$0" start
    ;;
  status)
    each status_one
    ;;
  logs)
    exec tail -n 20 -F "$RUN_DIR"/*.log
    ;;
  *)
    echo "usage: $0 {start|stop|restart|status|logs}"
    exit 1
    ;;
esac
