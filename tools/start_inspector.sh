#!/usr/bin/env bash
# Start the official MCP Inspector against our server and print a URL that actually works.
#
# Why a script: the Inspector was previously started ad hoc, and when that process was
# cleaned up the browser page the user still had open started failing with "fail to fetch"
# — a dead page with no explanation. This script (a) builds the server config from what is
# installed here instead of a hand-written one, (b) refuses to hand over a URL until the
# port really answers, and (c) tells you how to stop it.
#
# Usage:
#   tools/start_inspector.sh                      # first installed version with a live session
#   tools/start_inspector.sh --ads-root /usr/local/ADS2026_Update2.1
#   tools/start_inspector.sh --home /tmp/ads-mcp-scratch-home-2027 --session 867544
#   tools/start_inspector.sh --surface native     # static tool list (stock-like)
#   tools/start_inspector.sh --stop               # stop the Inspector this script started
#
# Cleanup is by PID file, never `pkill -f "node .*/mcp-inspector"`: a name-pattern kill matches
# other projects' Inspectors, matches sibling runs, and can match this very script's own command
# line (the standing rule in tools/ads_headless.sh). Config and log are per-run files so two
# concurrent runs cannot overwrite each other or hand over someone else's URL.
#
# Session discovery also never looks in $HOME unless --home or --allow-user-home is given: the
# HOME it finds is exported to the server, so picking the operator's own registry would point
# connect_session at their live GUI ADS.
#
# Verification deps stay outside the repo (see tools/drive_inspector.mjs):
#   mkdir -p /tmp/ads-mcp-npm && cd /tmp/ads-mcp-npm \
#     && npm i @modelcontextprotocol/inspector puppeteer-core
set -uo pipefail

ROOT_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_REPO" || exit 2

NPM_DIR="${ADS_MCP_NPM_DIR:-/tmp/ads-mcp-npm}"
ADS_ROOT=""
REG_HOME=""
SESSION_PID=""
SURFACE="split"
PORT="${ADS_MCP_INSPECTOR_PORT:-6274}"
ALLOW_USER_HOME=0
BINARY="$ROOT_REPO/mcp/target/debug/ads-mcp-classic"
# Fixed, per-port pid file so `--stop` from another shell finds the run; per-RUN config and log
# so two concurrent runs do not write the same files and hand each other's URL.
PIDFILE="${ADS_MCP_INSPECTOR_PIDFILE:-$NPM_DIR/inspector-$PORT.pid}"
RUN_ID="$$-$(date +%s)"
CFG="$NPM_DIR/inspector-config-$PORT-$RUN_ID.json"
LOG="$NPM_DIR/ads-mcp-inspector-$PORT-$RUN_ID.log"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --ads-root) ADS_ROOT="${2:-}"; shift 2 ;;
    --home) REG_HOME="${2:-}"; shift 2 ;;
    --session) SESSION_PID="${2:-}"; shift 2 ;;
    --surface) SURFACE="${2:-}"; shift 2 ;;
    --binary) BINARY="${2:-}"; shift 2 ;;
    --port) PORT="${2:-}"; shift 2 ;;
    --allow-user-home) ALLOW_USER_HOME=1; shift ;;
    --stop)
      # Kill exactly the process we started, by pid, after proving /proc says it still IS that
      # process (a recycled pid must never be killed).
      [[ -f "$PIDFILE" ]] || { echo "no pid file at $PIDFILE — this script has no Inspector registered to stop."
        echo "It deliberately does not fall back to 'pkill -f mcp-inspector': that would kill other"
        echo "projects' Inspectors and this script's own command line."
        exit 0; }
      ipid="$(cat "$PIDFILE" 2>/dev/null || true)"
      if [[ ! "$ipid" =~ ^[0-9]+$ ]]; then
        echo "pid file $PIDFILE is malformed ('${ipid}'); removing it, killing nothing" >&2
        rm -f "$PIDFILE"; exit 1
      fi
      if ! kill -0 "$ipid" 2>/dev/null; then
        echo "pid $ipid is already gone; cleaning up $PIDFILE"
        rm -f "$PIDFILE" "${PIDFILE}.paths"; exit 0
      fi
      if ! tr '\0' '\n' < "/proc/$ipid/cmdline" 2>/dev/null | grep -q "mcp-inspector"; then
        echo "pid $ipid is alive but is NOT the Inspector we started (pid recycled); killing nothing" >&2
        rm -f "$PIDFILE" "${PIDFILE}.paths"; exit 1
      fi
      pgid="$(ps -o pgid= -p "$ipid" 2>/dev/null | tr -d ' ' || true)"
      if [[ -n "$pgid" && "$pgid" == "$ipid" ]]; then
        # We launched it with setsid, so it leads its own group and the Inspector's own node
        # children go with it.
        kill -TERM "-$ipid" 2>/dev/null || true; sleep 2
        kill -KILL "-$ipid" 2>/dev/null || true
        echo "stopped Inspector process group $ipid"
      else
        kill -TERM "$ipid" 2>/dev/null || true; sleep 2
        kill -KILL "$ipid" 2>/dev/null || true
        echo "stopped Inspector pid $ipid (group $pgid left alone: it is not our own group)"
      fi
      [[ -f "${PIDFILE}.paths" ]] && xargs -a "${PIDFILE}.paths" rm -f 2>/dev/null
      rm -f "$PIDFILE" "${PIDFILE}.paths"
      exit 0 ;;
    -h|--help) sed -n '2,28p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown argument: $1 (try --help)" >&2; exit 2 ;;
  esac
done

[[ -d "$NPM_DIR/node_modules/@modelcontextprotocol/inspector" ]] || {
  echo "Inspector not installed. Run:"
  echo "  mkdir -p $NPM_DIR && cd $NPM_DIR && npm i @modelcontextprotocol/inspector puppeteer-core"
  exit 2
}
[[ -x "$BINARY" ]] || { echo "no server binary at $BINARY — (cd mcp && cargo build)"; exit 2; }

# ---------------------------------------------------------------- find a version to point at
if [[ -z "$ADS_ROOT" ]]; then
  for r in /usr/local/ADS2027 /usr/local/ADS* /opt/ADS*; do
    [[ -f "$r/config/de_ver.cfg" ]] && { ADS_ROOT="$r"; break; }
  done
fi
[[ -n "$ADS_ROOT" && -d "$ADS_ROOT" ]] || { echo "no ADS install found; pass --ads-root"; exit 2; }
ADS_VERSION="$(sed -n 's/^VERSION=//p' "$ADS_ROOT/config/de_ver.cfg" | head -1)"
PY="$ADS_ROOT/tools/python/bin/python3"

# A session record is what makes the split surface interesting at all (that is where
# connect_session lives), so look for one but do not require it.
if [[ -z "$REG_HOME" || -z "$SESSION_PID" ]]; then
  HOME_CANDIDATES=()
  [[ $ALLOW_USER_HOME -eq 1 ]] && HOME_CANDIDATES+=("$HOME")
  HOME_CANDIDATES+=(/tmp/ads-mcp-scratch-home*)
  if [[ $ALLOW_USER_HOME -eq 1 ]]; then
    echo "  !! --allow-user-home: the server may be pointed at YOUR OWN session registry under $HOME."
  fi
  for h in "${HOME_CANDIDATES[@]}"; do
    [[ -d "$h/hpeesof/de/sessions" ]] || continue
    for rec in "$h"/hpeesof/de/sessions/*.json; do
      [[ -f "$rec" ]] || continue
      pid="$(sed -n 's/.*"pid"[[:space:]]*:[[:space:]]*\([0-9]\+\).*/\1/p' "$rec" | head -1)"
      [[ -n "$pid" && -d "/proc/$pid" ]] || continue
      # /proc exe, not pgrep: ADS re-execs so argv[0] is bare `hpeesofde`
      [[ "$(readlink -f "/proc/$pid/exe" 2>/dev/null)" == "$ADS_ROOT/bin/hpeesofde" ]] || continue
      REG_HOME="$h"; SESSION_PID="$pid"; break 2
    done
  done
fi

SERVER_NAME="ads-classic-$SURFACE"
ENV_JSON="$(python3 - "$REG_HOME" "$ADS_ROOT" "$PY" <<'PY'
import json, sys
home, root, py = sys.argv[1], sys.argv[2], sys.argv[3]
env = {"HPEESOF_DIR": root, "ADS_MCP_PYTHON": py}
if home: env["HOME"] = home
print(json.dumps(env))
PY
)"
cat > "$CFG" <<EOF
{
  "mcpServers": {
    "$SERVER_NAME": {
      "command": "$BINARY",
      "args": ["--surface", "$SURFACE"],
      "env": $ENV_JSON
    }
  }
}
EOF

echo "▶ starting MCP Inspector (surface=$SURFACE, ads=$ADS_ROOT ${ADS_VERSION:+[$ADS_VERSION]})"
[[ -n "$SESSION_PID" ]] && echo "  live GUI session: pid $SESSION_PID under HOME=$REG_HOME" \
  || echo "  (no live GUI session for this root: connect_session will report no session —" \
     echo "   start one with tools/ads_headless.sh start --home <sandbox-home> --ads $ADS_ROOT --ws <_wrk> )"

if [[ -f "$PIDFILE" ]]; then
  oldpid="$(cat "$PIDFILE" 2>/dev/null || true)"
  if [[ "$oldpid" =~ ^[0-9]+$ ]] && kill -0 "$oldpid" 2>/dev/null; then
    echo "an Inspector started by this script is already running (pid $oldpid, $PIDFILE)." >&2
    echo "Stop it first: $0 --stop" >&2
    exit 1
  fi
  echo "removing stale pid file $PIDFILE (pid ${oldpid:-?} is not alive)"
  rm -f "$PIDFILE"
fi
mkdir -p "$NPM_DIR"
setsid nohup node "$NPM_DIR/node_modules/.bin/mcp-inspector" --web \
  --config "$CFG" --server "$SERVER_NAME" --transport stdio \
  >"$LOG" 2>&1 &
CHILD=$!
echo "$CHILD" > "$PIDFILE"
printf '%s\n%s\n' "$CFG" "$LOG" > "${PIDFILE}.paths"

# Hand over a URL only once the port actually serves; a dead page is worse than waiting.
URL=""
for _ in $(seq 1 60); do
  sleep 1
  URL="$(grep -oE 'http://127\.0\.0\.1:[0-9]+\?MCP_INSPECTOR_API_TOKEN=[0-9a-f]+' "$LOG" | head -1)"
  if [[ -n "$URL" ]] && curl -sf -o /dev/null --max-time 3 "${URL%%\?*}/"; then break; fi
  URL=""
done

if [[ -z "$URL" ]]; then
  echo "✗ Inspector never served on port $PORT — last log lines:"; tail -15 "$LOG"; exit 1
fi

cat <<EOF

✓ Inspector is up and answering (pid $CHILD, log $LOG)

  open this in your browser:
    $URL

  then, in the UI:
    1. flip the switch on the "ads-classic-$SURFACE" card to Connect;
    2. Tools tab — idle list has no execute_python;
    3. run connect_session$([[ -n "$SESSION_PID" ]] && echo " with session_id $SESSION_PID");
    4. the header shows "List updated" — click Refresh: execute_python, workspace_summary
       and disconnect_session appear without reconnecting;
    5. run disconnect_session, Refresh again — they are gone.

  config:  $CFG
  log:     $LOG
  pidfile: $PIDFILE (pid $CHILD)

  the same five steps are asserted automatically by tools/drive_inspector.mjs
  (keep diagnostic output local), so the browser is the human-visible mile, not the gate.

  two things you will see that are NOT our server misbehaving:
    * toggling "Paginated" pops "Failed to save pagination setting — Server list is
      read-only for this session": we launch with --config on purpose (hermetic, writes
      nothing to your HOME), and --config makes the Inspector's own UI read-only.
    * the Inspector probes resources/list and prompts/list even though we advertise only
      {"tools":{}}; both answer with empty lists here — and the stock binary answers
      identically (measured), so it is parity, not leniency. See tools/verify_protocol_matrix.py.

  stop it: $0 --stop
EOF
