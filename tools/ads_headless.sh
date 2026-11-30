#!/usr/bin/env bash
# Run an isolated ADS GUI on Xvfb for integration tests.
# Use start, wait, status and stop with the same --home directory.
# The HOME identifies the owned ADS process group. A display may be shared.
# Use --ads to select the installation and -d to select the display.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOME_DIR="${HOME}"
ADS_ROOT="${HPEESOF_DIR:-/usr/local/ADS2026_Update2.1}"
WS=""
FORCE_PGRP=""
DISPLAY_NUM=":77"

while [ $# -gt 0 ]; do
  case "$1" in
    start|status|stop|wait|logs) CMD="$1"; shift ;;
    --home) HOME_DIR="$2"; HOME_GIVEN=1; shift 2 ;;
    --ads) ADS_ROOT="$2"; shift 2 ;;
    --ws) WS="$2"; shift 2 ;;
    -d|--display) DISPLAY_NUM="$2"; DISPLAY_GIVEN=1; shift 2 ;;
    --timeout) WAIT_TIMEOUT="$2"; shift 2 ;;
    --pgid) FORCE_PGRP="$2"; shift 2 ;;
    *)
      # A bare integer is the `wait` timeout, which is what the usage block has always
      # advertised (`wait [--home DIR] [timeout_s]`) but the old parser rejected.
      if [[ "$1" =~ ^[0-9]+$ ]]; then
        WAIT_TIMEOUT="$1"; shift
      else
        echo "unknown arg: $1" >&2; exit 2
      fi ;;
  esac
done
CMD="${CMD:-status}"

# Refuse to touch the user's real HOME. `seed_eesoflic` writes (and backs up, and seds) 
# $HOME_DIR/.eesoflic — the license product-selection file. Doing that to the user's real 
# Keep test licensing configuration inside the selected scratch HOME. The
# default value of HOME_DIR is exactly that. `status`/`logs` only read, so they stay allowed.
if [ "$CMD" = "start" ] && [ "${HOME_GIVEN:-0}" != "1" ] && [ "$HOME_DIR" = "${HOME:-}" ]; then
  echo "refusing to start: --home is required (it would seed $HOME_DIR/.eesoflic, the user's real" >&2
  echo "license config). Pass an explicit sandbox, e.g. --home /tmp/ads-mcp-scratch-home-2027." >&2
  exit 2
fi

SESS_DIR="$HOME_DIR/hpeesof/de/sessions"
WORK="$ROOT/work"
# Per-instance state files, keyed by the sandbox HOME rather than by the display.
#
# Keying by DISPLAY_NUM was wrong in three ways: two instances sharing a display overwrote
# each other's pid file and log; `stop` then pointed at whatever the last `start` had written;
# and the recorded launcher pid usually exits early (ADS re-execs), so `kill` on it was a no-op
# and `stop` never actually stopped anything. An instance is identified by its HOME (start
# requires --home), so derive the id from it. Xvfb stays keyed by display on purpose: it *is*
# a per-display shared resource, and one instance must not tear down another's screen.
instance_id() {
  local key
  key="$(readlink -f "$HOME_DIR" 2>/dev/null || echo "$HOME_DIR")"
  printf '%s' "$key" | sha1sum | cut -c1-10
}
IID="$(instance_id)"
# The display an instance runs on is instance state, not caller state: `stop`/`status` used to
# fall back to the hard-coded :77 whenever the operator did not repeat `-d`, which meant a
# `stop --home X` on a :97 instance looked at the wrong Xvfb entirely. An explicit -d still wins.
if [ "${DISPLAY_GIVEN:-0}" != "1" ] && [ -f "$WORK/ads-$IID.display" ]; then
  DISPLAY_NUM="$(cat "$WORK/ads-$IID.display" 2>/dev/null || echo "$DISPLAY_NUM")"
fi
XVFB_PID="$WORK/xvfb-${DISPLAY_NUM#:}.pid"
XVFB_CREATED="$WORK/xvfb-${DISPLAY_NUM#:}.created"
XVFB_USERS="$WORK/xvfb-${DISPLAY_NUM#:}.users"
XVFB_LOG="$WORK/xvfb-${DISPLAY_NUM#:}.log"
# Per-instance ownership record: whoever started the X server writes its pid here. The three
# per-display files above are shared state that anyone can delete (this round a test fixture
# cleaning up after itself deleted a live instance's evidence, and `stop` then correctly refused
# to kill an X server we had ourselves started and printed "owned by instance …" for). Ownership
# must not rest on files that evaporate.
XVFB_MINE="$WORK/ads-$IID.xvfb"
ADS_PID="$WORK/ads-$IID.pid"
ADS_PGRP="$WORK/ads-$IID.pgid"
ADS_IDENTITIES="$WORK/ads-$IID.members"
ADS_STARTED="$WORK/ads-$IID.started"
ADS_DISPLAY="$WORK/ads-$IID.display"
LOG="$WORK/ads-headless-$IID.log"
mkdir -p "$WORK"

process_start_ticks() {
  local record
  record="$(cat "/proc/$1/stat" 2>/dev/null)" || return 1
  printf '%s\n' "${record##*) }" | awk '{print $20}'
}

# A persisted numeric group id can be reused after its processes have exited.
# Keep live (pid, start ticks) witnesses instead of treating that number as ownership.
group_identity_matches() {
  local group="$1" pid expected actual pg
  [ -f "$ADS_IDENTITIES" ] || return 1
  while read -r pid expected; do
    [[ "$pid" =~ ^[0-9]+$ && "$expected" =~ ^[0-9]+$ ]] || continue
    actual="$(process_start_ticks "$pid" || true)"
    [ "$actual" = "$expected" ] || continue
    pg="$(ps -o pgid= -p "$pid" 2>/dev/null | tr -d ' ' || true)"
    [ "$pg" = "$group" ] && return 0
  done < "$ADS_IDENTITIES"
  return 1
}

record_group_identities() {
  local group="$1" temporary pid started
  temporary="$(mktemp "$WORK/ads-$IID.members.XXXXXX")"
  for pid in $(instance_pgrp_members "$group"); do
    started="$(process_start_ticks "$pid" || true)"
    [ -n "$started" ] && printf '%s %s\n' "$pid" "$started" >> "$temporary"
  done
  mv "$temporary" "$ADS_IDENTITIES"
}

record_xvfb_identity() {
  local pid="$1" started
  started="$(process_start_ticks "$pid")" || return 1
  printf '%s\n' "$pid" > "$XVFB_PID"
  printf '%s %s %s\n' "$pid" "$DISPLAY_NUM" "$started" > "$XVFB_CREATED"
  printf '%s %s\n' "$pid" "$started" > "$XVFB_MINE"
}

xvfb_identity_matches() {
  local pid="$1" expected="" saved screen started f current
  [[ "$pid" =~ ^[0-9]+$ ]] && [ "$pid" -gt 1 ] || return 1
  [ "$(cat "/proc/$pid/comm" 2>/dev/null || true)" = "Xvfb" ] || return 1
  [ "$(stat -c %u "/proc/$pid" 2>/dev/null || true)" = "$(id -u)" ] || return 1
  tr '\0' '\n' < "/proc/$pid/cmdline" 2>/dev/null | grep -Fxq -- "$DISPLAY_NUM" || return 1
  if [ -f "$XVFB_CREATED" ]; then
    read -r saved screen started < "$XVFB_CREATED" || true
    if [ "$saved" = "$pid" ] && [ "$screen" = "$DISPLAY_NUM" ]; then expected="$started"; fi
  fi
  if [ -z "$expected" ]; then
    for f in "$WORK"/ads-*.xvfb; do
      [ -f "$f" ] || continue
      read -r saved started < "$f" || true
      if [ "$saved" = "$pid" ] && [ -n "$started" ]; then expected="$started"; break; fi
    done
  fi
  [ -n "$expected" ] || return 1
  current="$(process_start_ticks "$pid")" || return 1
  [ "$current" = "$expected" ]
}

xvfb_find_pid() {
  # Locate the Xvfb serving $1 WITHOUT a name-pattern kill. Exact argv fields only —
  # $1 == "Xvfb" and $2 == the display — restricted to our own uid, and only ever used as a
  # fallback when our own pid file is missing, which has happened (a bare `Xvfb :95` with no
  # pid file was left on this machine for days). Never returns this script's own pid.
  local disp="$1" dnum="${1#:}" pid uid args me
  me="$(id -u)"
  [ "$me" = "$$" ] && return 1
  while read -r pid uid args; do
    [ "$uid" = "$me" ] || continue
    [ "$pid" = "$$" ] && continue
    # shellcheck disable=SC2086
    set -- $args
    [ "${1:-}" = "Xvfb" ] && [ "${2:-}" = "$disp" ] && { printf '%s' "$pid"; return 0; }
  done < <(ps -eo pid=,uid=,args= 2>/dev/null)
  return 1
}

xvfb_claim() {
  # Record "instance $IID is using display $DISPLAY_NUM", pruning instances whose process
  # group is dead. This list — not a process-name scan — is what decides whether the last
  # `stop` may tear the screen down.
  local f="$XVFB_USERS" iid pg out=""
  : > "$f.tmp$$"
  [ -f "$f" ] && while read -r iid; do
    [ -n "$iid" ] || continue
    [ "$iid" = "$IID" ] && continue
    pg=""
    [ -f "$WORK/ads-$iid.pgid" ] && pg="$(cat "$WORK/ads-$iid.pgid" 2>/dev/null || true)"
    if [ -n "$pg" ] && [ -n "$(instance_pgrp_members "$pg")" ]; then
      printf '%s\n' "$iid" >> "$f.tmp$$"
    fi
  done < "$f"
  printf '%s\n' "$IID" >> "$f.tmp$$"
  mv "$f.tmp$$" "$f"
}

xvfb_pid_claimed() {
  # Echo the pid of an X server that a state file of THIS repo says we started, and that is
  # verifiably the process serving $DISPLAY_NUM right now. The live check is what keeps a stale
  # file for another display from granting ownership of a foreign X server.
  local f pid
  for f in "$WORK"/ads-*.xvfb; do
    [ -f "$f" ] || continue
    read -r pid _ < "$f" || true
    [ -n "$pid" ] || continue
    [ -d "/proc/$pid" ] || continue
    [ "$(cat "/proc/$pid/comm" 2>/dev/null || true)" = "Xvfb" ] || continue
    if tr '\0' '\n' < "/proc/$pid/cmdline" 2>/dev/null | grep -qx "$DISPLAY_NUM"; then
      printf '%s\n' "$pid"
      return 0
    fi
  done
  return 1
}

xvfb_owned() {
  # Did THIS repo put an X server on $DISPLAY_NUM? The per-display artefacts prove it, and only
  # ensure_xvfb ever writes them: the ownership marker, the pid file, the log it redirected.
  # The pid file counts on its own so that instances started before the marker existed are still
  # reclaimable instead of being immortal. Plus the per-instance claim, which survives someone
  # deleting the per-display files out from under us.
  [ -f "$XVFB_CREATED" ] || [ -f "$XVFB_PID" ] || [ -f "$XVFB_LOG" ] || xvfb_pid_claimed >/dev/null 2>&1
}

prune_stale_xvfb_claim() {
  # Remove only this instance's bookkeeping, never signal a numeric PID here.
  [ -f "$XVFB_MINE" ] || return 0
  local saved started actual comm
  read -r saved started < "$XVFB_MINE" || true
  if [[ "${saved:-}" =~ ^[0-9]+$ && "${started:-}" =~ ^[0-9]+$ ]]; then
    actual="$(process_start_ticks "$saved" || true)"
    comm="$(cat "/proc/$saved/comm" 2>/dev/null || true)"
    if [ "$actual" = "$started" ] && [ "$comm" = "Xvfb" ]; then return 0; fi
  fi
  rm -f "$XVFB_MINE"
}

xvfb_release() {
  # Drop this instance from the display and reap Xvfb only if nobody else is left on it.
  local f="$XVFB_USERS" iid pg remaining=""
  prune_stale_xvfb_claim
  xvfb_owned || { [ -f "$f" ] || return 0; }
  # Someone deleted the reservation file behind us; recreate it empty so the read below has a
  # real (empty) input rather than a failed redirect under `set -e`.
  [ -f "$f" ] || : > "$f"
  : > "$f.tmp$$"
  while read -r iid; do
    [ -n "$iid" ] || continue
    [ "$iid" = "$IID" ] && continue
    pg=""
    [ -f "$WORK/ads-$iid.pgid" ] && pg="$(cat "$WORK/ads-$iid.pgid" 2>/dev/null || true)"
    if [ -n "$pg" ] && [ -n "$(instance_pgrp_members "$pg")" ]; then
      printf '%s\n' "$iid" >> "$f.tmp$$"
      remaining="$remaining $iid"
    fi
  done < "$f"
  if [ -n "$remaining" ]; then
    mv "$f.tmp$$" "$f"
    echo "Xvfb $DISPLAY_NUM left running: still in use by instance(s)$remaining"
    return 0
  fi
  rm -f "$f.tmp$$"
  if ! xvfb_owned; then
    echo "Xvfb $DISPLAY_NUM was not started by this repo (no $XVFB_CREATED / $XVFB_PID / $XVFB_LOG) — leaving it alone"
    return 0
  fi
  local pid=""
  [ -f "$XVFB_PID" ] && pid="$(cat "$XVFB_PID" 2>/dev/null || true)"
  if [ -n "$pid" ] && [ ! -d "/proc/$pid" ]; then pid=""; fi
  if [ -z "$pid" ]; then
    # The per-display pid file is gone: fall back to our own per-instance claim, which is exactly
    # the evidence that cannot be deleted by whoever removed the shared markers.
    pid="$(xvfb_pid_claimed || true)"
    [ -n "$pid" ] && echo "recovered Xvfb pid $pid for $DISPLAY_NUM from the per-instance ownership record"
  fi
  if [ -z "$pid" ]; then
    # pid file lost (crash, reboot-and-forget, manual rm): fall back to an exact-argv match,
    # and only for a display whose Xvfb we demonstrably created and whose log we own.
    [ -f "$XVFB_LOG" ] || { echo "no pid file and no $XVFB_LOG for $DISPLAY_NUM — not killing an X server we cannot account for" >&2; return 0; }
    pid="$(xvfb_find_pid "$DISPLAY_NUM" || true)"
    [ -n "$pid" ] && echo "recovered Xvfb pid $pid for $DISPLAY_NUM by exact argv match"
  fi
  if [ -z "$pid" ]; then
    echo "Xvfb on $DISPLAY_NUM is already gone"
  elif [ "$pid" = "$$" ]; then
    echo "refusing to kill pid $pid: that is this script" >&2
  else
    if ! xvfb_identity_matches "$pid"; then
      echo "refusing to signal stale or unverified Xvfb pid $pid on $DISPLAY_NUM" >&2
      return 0
    fi
    kill -TERM "$pid" 2>/dev/null || true
    sleep 1
    if xvfb_identity_matches "$pid"; then kill -KILL "$pid" 2>/dev/null || true; fi
    echo "reclaimed Xvfb $DISPLAY_NUM (pid $pid) — last instance on this display stopped"
    # Every claim file naming this pid describes the X server that is now gone — including the
    # ones written by instances that left earlier and took the "still in use" branch. Leaving
    # them behind is how ownership accounting accumulates files that only *look* like live claims.
    # NB: a distinct loop variable, not `f` — `f` is this function's users file, and bash `for`
    # has no scope: reusing it made the `rm -f` below delete the wrong thing and leak `.users`
    # (caught by test_xvfb_outlives_the_first_instance_and_dies_with_the_last on the first run).
    local cf
    for cf in "$WORK"/ads-*.xvfb; do
      [ -f "$cf" ] || continue
      if [ "$(awk '{print $1}' "$cf" 2>/dev/null || true)" = "$pid" ]; then rm -f "$cf"; fi
    done
  fi
  rm -f "$XVFB_PID" "$XVFB_CREATED" "$f" "$XVFB_LOG" "$XVFB_MINE"
}

instance_pgrp_members() {
  # List pids belonging to process group $1. Reads ps, never a name pattern: `pgrep -f`/`pkill -f`
  # can match this script's own command line and matches sibling instances.
  ps -eo pid=,pgid=,args= 2>/dev/null | awk -v g="$1" '$2==g {print $1}' | tr '\n' ' '
}

record_pid() {   # the "pid" field of a session record, or empty
  sed -n 's/.*"pid"[[:space:]]*:[[:space:]]*\([0-9]\+\).*/\1/p' "$1" 2>/dev/null | head -1
}

instance_records() {
  # Session records that belong to THIS instance: written at or after our own `start`, and whose
  # pid is a member of our own process group. A bare `ls $SESS_DIR/*.json` was not enough — with
  # a shared HOME it reported a sibling instance's (or the operator's own GUI's) record as ours
  # and told `wait`/`status` the instance was ready.
  local pgrp="$1" since="$2" rec pid out="" members
  [ -n "$pgrp" ] || { printf ''; return 0; }
  members=" $(instance_pgrp_members "$pgrp") "
  for rec in "$SESS_DIR"/*.json; do
    [ -f "$rec" ] || continue
    [ "$(stat -c %Y "$rec" 2>/dev/null || echo 0)" -ge "$since" ] || continue
    pid="$(record_pid "$rec")"
    [ -n "$pid" ] || continue
    case "$members" in *" $pid "*) out="$out $rec" ;; esac
  done
  printf '%s' "${out# }"
}

seed_eesoflic() {
  # $HOME/.eesoflic holds the license product selection.  AUTOSTART=false is what
  # makes ADS block on the "which product?" dialog at every launch.
  local f="$HOME_DIR/.eesoflic"
  mkdir -p "$HOME_DIR"
  [ -f "$f" ] && cp -a "$f" "$f.bak-$(date +%Y%m%d-%H%M%S)"
  if [ -f "$f" ] && grep -q "^ADS_PRODSEL_AUTOSTART" "$f"; then
    sed -i 's/^ADS_PRODSEL_AUTOSTART *=.*/ADS_PRODSEL_AUTOSTART = true/' "$f"
  else
    echo 'ADS_PRODSEL_AUTOSTART = true' >> "$f"
  fi
  grep -q "^ADS_PRODSEL_PREVIOUS" "$f" || echo 'ADS_PRODSEL_PREVIOUS = b_pwad_inclusive' >> "$f"
  echo "seeded $f:"; sed 's/^/    /' "$f"
}

ensure_xvfb() {
  # "Already on the display" is recorded as *not ours*: an X server this repo did not create is
  # never reaped by this repo. The marker file is written separately from the pid file so that a
  # lost pid file still cannot make a foreign X server look like ours.
  if DISPLAY=$DISPLAY_NUM xdpyinfo -display "$DISPLAY_NUM" >/dev/null 2>&1; then
    echo "Xvfb already on $DISPLAY_NUM (not started by this instance; will not be reaped by it)"
    return
  fi
  setsid Xvfb "$DISPLAY_NUM" -screen 0 1600x1200x24 > "$XVFB_LOG" 2>&1 &
  local xp; xp=$!
  echo "$xp" > "$XVFB_PID"
  sleep 3
  DISPLAY=$DISPLAY_NUM xdpyinfo -display "$DISPLAY_NUM" >/dev/null 2>&1 || {
    echo "Xvfb failed to start; see $XVFB_LOG" >&2; exit 1; }
  # `setsid` may fork, in which case $! is not the X server. Re-resolve by exact argv so the
  # pid file we hand to `stop` names the process that is actually serving the display.
  local real; real="$(xvfb_find_pid "$DISPLAY_NUM" || true)"
  if [ -n "$real" ] && [ "$real" != "$xp" ]; then
    xp="$real"
  fi
  record_xvfb_identity "$xp"
  echo "Xvfb started on $DISPLAY_NUM (pid $xp, owned by instance $IID)"
}

do_start() {
  seed_eesoflic
  ensure_xvfb
  # Re-entry guard. `kill -0 $(cat $ADS_PID)` probed the *launcher*, which ADS re-execs away
  # within moments — so a second `start` on the same --home sailed through and overwrote
  # $ADS_PGRP, orphaning the first instance's process group so that nothing could ever stop it.
  # The group is the thing we can still act on, so the group is what we test.
  local prev_pg="" live=""
  [ -f "$ADS_PGRP" ] && prev_pg="$(cat "$ADS_PGRP" 2>/dev/null || true)"
  # A previous run may have died before it could write the group file (or died inside the
  # re-exec window). Recover it the way `stop` does — from the launcher pid we recorded, which
  # setsid made the group leader — rather than declaring the instance absent.
  if [ -z "$prev_pg" ] && [ -f "$ADS_PID" ]; then
    prev_pg="$(discover_pgrp "$(cat "$ADS_PID" 2>/dev/null || echo '')" || true)"
    [ -n "$prev_pg" ] && echo "recovered process group $prev_pg from the recorded launcher pid"
  fi
  [ -n "$prev_pg" ] && live="$(instance_pgrp_members "$prev_pg")"
  if [ -z "$live" ] && [ -f "$ADS_PID" ] && kill -0 "$(cat "$ADS_PID" 2>/dev/null || echo 0)" 2>/dev/null; then
    live="$(cat "$ADS_PID")"
  fi
  if [ -n "$live" ]; then
    echo "ADS already running for instance $IID: process group ${prev_pg:-?} still has live" >&2
    echo "processes ($live). Run 'tools/ads_headless.sh stop --home $HOME_DIR' first." >&2
    echo "Refusing to overwrite $ADS_PGRP — that is how an unstopppable instance was made." >&2
    exit 1
  fi
  # No live group, but stale bookkeeping from a crashed/`kill -9`ed run: drop it and its
  # display reservation so the new run cannot inherit a phantom owner.
  if [ -n "$prev_pg" ]; then
    echo "clearing stale state for instance $IID (group $prev_pg has no live members)"
    rm -f "$ADS_PGRP" "$ADS_PID"
  fi
  # ADS drops de_sim.cfg/hpeesofsim.cfg in the CWD, and an ADS run started from a directory
  # reads that directory's leftovers back — which is how gates used to contaminate each other
  #. This used to be $WORK: inside the repository, shared by every instance. So the
  # droppings were both a cross-instance channel and a permanently dirty tree. Per instance and
  # outside the tree: `verify_clean_tree` stays strict instead of learning to exempt a directory,
  # and two instances can no longer read each other's session config.
  CWD_DIR="${TMPDIR:-/tmp}/ads-headless-cwd-$IID"
  if ! mkdir -p "$CWD_DIR"; then
    echo "cannot create launcher cwd $CWD_DIR" >&2
    exit 1
  fi
  cd "$CWD_DIR"
  local args=()
  [ -n "$WS" ] && args+=("$WS")
  DISPLAY="$DISPLAY_NUM" HOME="$HOME_DIR" HPEESOF_DIR="$ADS_ROOT" \
    ADS_LICENSE_FILE="${ADS_LICENSE_FILE:-27009@localhost}" \
    LD_LIBRARY_PATH="$ADS_ROOT/lib/linux_x86_64" \
    setsid python3 -I "$ROOT/tools/supervise_gui.py" "$ADS_ROOT/bin/ads" "${args[@]}" > "$LOG" 2>&1 &
  local lp; lp=$!
  echo "$lp" > "$ADS_PID"
  date +%s > "$ADS_STARTED"
  echo "$DISPLAY_NUM" > "$ADS_DISPLAY"
  # The supervisor stays alive across ADS's launcher replacements. Its start time
  # is a stable ownership witness for this process group, including GUI startup.
  local pg="" try
  for try in 1 2 3 4 5; do
    pg="$(ps -o pgid= -p "$lp" 2>/dev/null | tr -d ' ' || true)"
    [ "$pg" = "$lp" ] && break
    sleep 0.4
  done
  if [ "$pg" != "$lp" ]; then
    echo "cannot confirm the new supervisor's private process group" >&2
    return 1
  fi
  echo "$pg" > "$ADS_PGRP"
  record_group_identities "$pg"
  xvfb_claim
  echo "ADS launched (launcher pid $lp, pgrp ${pg:-?}, instance $IID), display $DISPLAY_NUM, home $HOME_DIR"
  echo "log: $LOG"
  echo "now:  tools/ads_headless.sh wait --home $HOME_DIR   then"
  echo "      tools/verify_session.py --home $HOME_DIR --use-compat-worker --open-workspace <path>"
}

do_wait() {
  # "Ready" means: a session record created AFTER this instance's own `start", whose pid is a
  # member of this instance's process group. The old test was `compgen -G $SESS_DIR/*.json`,
  # which returned ready on any record in the HOME — including a sibling instance's or the
  # operator's own GUI session sitting in a shared sandbox HOME.
  local timeout="${1:-300}" i=0 pgrp="" since=0 mine="" foreign=""
  [ -f "$ADS_PGRP" ] && pgrp="$(cat "$ADS_PGRP" 2>/dev/null || true)"
  [ -n "$pgrp" ] || pgrp="$(discover_pgrp "$(cat "$ADS_PID" 2>/dev/null || echo '')" || true)"
  [ -f "$ADS_STARTED" ] && since="$(cat "$ADS_STARTED" 2>/dev/null || echo 0)"
  if [ -z "$pgrp" ]; then
    echo "no process group recorded for instance $IID ($ADS_PGRP / $ADS_PID absent) — I cannot" >&2
    echo "tell my own session record from anyone else's, so I will not call a registry 'ready'." >&2
    return 1
  fi
  while [ "$i" -lt "$timeout" ]; do
    if ! group_identity_matches "$pgrp"; then
      echo "cannot verify process-group ownership for instance $IID; refusing registry readiness" >&2
      return 1
    fi
    record_group_identities "$pgrp"
    mine="$(instance_records "$pgrp" "$since")"
    if [ -n "$mine" ]; then
      echo "registry ready after ${i}s (this instance's records only):"; cat $mine; return 0
    fi
    if grep -qi "encountered a problem\|failed to start" "$LOG" 2>/dev/null; then
      echo "ADS crashed; tail of $LOG:" >&2; tail -15 "$LOG" >&2; return 1
    fi
    foreign="$(compgen -G "$SESS_DIR/*.json" > /dev/null 2>&1 && echo yes || true)"
    sleep 5; i=$((i+5))
  done
  echo "timeout after ${timeout}s (addons load ~75-150 s after the DE window; check $LOG)" >&2
  if [ "$foreign" = "yes" ]; then
    echo "note: $SESS_DIR is not empty, but none of those records were created after this" >&2
    echo "      instance started ($since) inside process group $pgrp — they belong to someone" >&2
    echo "      else and are deliberately not reported as ready." >&2
  fi
  return 1
}

do_status() {
  echo "instance  : $IID"
  echo "display   : $DISPLAY_NUM"
  echo "home      : $HOME_DIR"
  echo "ads       : $ADS_ROOT"
  echo "launcher  : $( [ -f "$ADS_PID" ] && cat "$ADS_PID" || echo - )"
  # Scoped to this instance's process group. The old global `pgrep -f "portmapper.*-env de_sim"`
  # reported sibling instances' DE processes as ours, which made one instance look alive because
  # another one was.
  local pgrp=""; [ -f "$ADS_PGRP" ] && pgrp="$(cat "$ADS_PGRP" 2>/dev/null || true)"
  if [ -z "$pgrp" ]; then
    pgrp="$(discover_pgrp || true)"
  fi
  if [ -z "$pgrp" ] && [ -f "$ADS_PID" ]; then
    local lp2; lp2="$(cat "$ADS_PID" 2>/dev/null || true)"
    pgrp="$(discover_pgrp "${lp2:-}" || true)"
  fi
  local depids=""
  if [ -n "$pgrp" ]; then depids="$(instance_pgrp_members "$pgrp")"; fi
  echo "de pids   : ${depids:-none-in-this-instance}"
  local cands; cands="$(status_home_candidates)"
  if [ -n "$cands" ]; then
    echo "HOME match: $cands  (diagnostic only — ADS hands a launcher's HOME down to unrelated"
    echo "            trees, so these are NOT used to decide what to kill)"
  fi
  echo "bridge log:"; grep "ads-mcp-bridge" "$LOG" 2>/dev/null | sed 's/^/    /' || echo "    (none yet)"
  local since="0"; [ -f "$ADS_STARTED" ] && since="$(cat "$ADS_STARTED" 2>/dev/null || echo 0)"
  local total ours
  total="$(ls "$SESS_DIR"/*.json 2>/dev/null | wc -l)"
  ours="$(instance_records "${pgrp:-}" "$since")"
  local ours_count; ours_count="$(printf '%s' "${ours}" | wc -w | tr -d ' ')"
  echo "registry  : $total record(s) in $SESS_DIR, $ours_count of them MINE"
  echo "            (mine = written after $(date -d "@$since" '+%Y-%m-%dT%H:%M:%S' 2>/dev/null || echo "$since")"
  echo "             and its pid is in my process group ${pgrp:-none})"
  if [ "$total" != "0" ] && [ -z "$ours" ]; then
    echo "            the others belong to a different instance or to a GUI you started yourself."
  fi
  local xpid=""; [ -f "$XVFB_PID" ] && xpid="$(cat "$XVFB_PID" 2>/dev/null || true)"
  [ -n "$xpid" ] && [ ! -d "/proc/$xpid" ] && xpid=""
  [ -z "$xpid" ] && xpid="$(xvfb_find_pid "$DISPLAY_NUM" 2>/dev/null || true)"
  # The ownership label must consider the per-instance claim too: after the shared markers were
  # deleted, `status` reported a screen we had started as "not started by this repo", which is how
  # an orphan kept surviving a round of "cleanup".
  local own="not started by this repo"
  if [ -f "$XVFB_CREATED" ] || [ -f "$XVFB_PID" ] || [ -f "$XVFB_LOG" ] || xvfb_pid_claimed >/dev/null 2>&1; then
    own="owned by this repo"
  fi
  echo "xvfb      : ${xpid:-none on $DISPLAY_NUM}  ($own)"
  [ -f "$LOG" ] && { echo "last log  :"; tail -3 "$LOG" | sed 's/^/    /'; }
}

discover_pgrp() {
  # Recover the process group we created at start, even when the launcher pid has already
  # re-execed and vanished. `setsid` makes that pid the session/group leader, so the group id IS
  # the recorded launcher pid, and the group keeps existing while its descendants live (measured
  # with real ADS). The caller passes the pid we recorded at start; membership is decided by the
  # kernel's group id, so nothing is guessed from names or environment.
  #
  # Do NOT "improve" this by matching HOME= from /proc/<pid>/environ: measured on this machine,
  # the user's own GUI ADS session and a scratch instance both carry HOME=/tmp/ads-mcp-scratch-home-2027,
  # because ADS's launcher hands its own HOME down the tree. Group-kill on that match would reap
  # the user's session — a hard red line.
  local want="${1:-}" pg
  [ -n "$want" ] || return 0
  pg="$(instance_pgrp_members "$want")"
  if [ -n "$pg" ]; then printf '%s' "$want"; fi
  return 0
}

status_home_candidates() {
  # Read-only diagnostic, never a kill target: processes whose environment carries our sandbox
  # HOME. Reported with a caveat because ADS hands a launcher's HOME down to unrelated trees.
  local pid out=""
  for pid in /proc/[0-9]*; do
    pid="${pid##*/}"
    [ -r "/proc/$pid/environ" ] || continue
    # The redirect failure is reported by the shell, not by tr, so the whole read is wrapped in
    # a subshell: root-owned /proc/<pid>/environ otherwise sprays errors on every scan.
    if ( tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null | grep -Fxq "HOME=$HOME_DIR" ) 2>/dev/null; then
      out="$out $pid"
    fi
  done
  printf '%s' "${out# }"
  return 0
}
do_stop() {
  # Reap exactly this instance: its own process group, from the file we wrote at start, or
  # verified by live pid/start-time witnesses. Never by name pattern or HOME.
  local launcher=""
  [ -f "$ADS_PID" ] && launcher="$(cat "$ADS_PID" 2>/dev/null || true)"
  local pgrp=""; [ -f "$ADS_PGRP" ] && pgrp="$(cat "$ADS_PGRP" 2>/dev/null || true)"
  if [ -n "$FORCE_PGRP" ]; then pgrp="$FORCE_PGRP"; fi
  if [ -z "$pgrp" ] && [ -n "$launcher" ]; then
    # setsid made the launcher the group leader, so the group id equals it.
    pgrp="$(discover_pgrp "$launcher" || true)"
    if [ -n "$pgrp" ]; then
      echo "recovered process group $pgrp from the launcher pid recorded at start"
    fi
  fi
  local own_pg; own_pg="$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ' || true)"
  if [ -n "$pgrp" ] && [ "$pgrp" = "$own_pg" ]; then
    echo "refusing to kill process group $pgrp: that is this script's own group" >&2
    return 1
  fi
  if [ -n "$pgrp" ]; then
    local members; members="$(instance_pgrp_members "$pgrp")"
    if [ -n "$members" ]; then
      if ! group_identity_matches "$pgrp"; then
        if [ "$FORCE_PGRP" != "$pgrp" ]; then
          echo "refusing to signal unverified process group $pgrp; persisted ids may have been reused" >&2
          echo "Inspect the processes, then pass --pgid only for a confirmed owned group." >&2
          return 1
        fi
        echo "using operator-confirmed process group override $pgrp"
      fi
      record_group_identities "$pgrp"
      kill -TERM "-$pgrp" 2>/dev/null || true
      echo "sent SIGTERM to process group $pgrp (members: $members)"
      local term_try
      for term_try in {1..16}; do
        members="$(instance_pgrp_members "$pgrp")"
        [ -z "$members" ] && break
        group_identity_matches "$pgrp" || break
        sleep 0.5
      done
      if [ -n "$members" ] && group_identity_matches "$pgrp"; then
        kill -KILL "-$pgrp" 2>/dev/null || true
        # Report what is true *after* the kill, not the list we measured before it. The old line
        # printed a pre-SIGKILL snapshot under the words "survivors were", so an operator (rightly)
        # read it as "SIGKILL failed to reap 1829609" when that process had in fact just been
        # killed. Poll briefly, and if something genuinely remains, name its state so an
        # uninterruptible (D) or unreaped (Z) process is distinguishable from a lie.
        local left="" try2 st state
        for try2 in 1 2 3 4 5 6; do
          left="$(instance_pgrp_members "$pgrp")"
          [ -z "$left" ] && break
          sleep 0.5
        done
        if [ -z "$left" ]; then
          echo "group $pgrp reaped (SIGTERM then SIGKILL; members before the kill: $members)"
        else
          echo "group $pgrp still has: $left"
          for st in $left; do
            state="$(cut -d')' -f2- "/proc/$st/stat" 2>/dev/null | awk '{print $1}')"
            echo "    pid $st state ${state:-?} (D=uninterruptible in kernel, Z=zombie awaiting reaper)"
          done
        fi
      fi
    else
      echo "no live processes in group $pgrp (instance already gone)"
    fi
    rm -f "$ADS_PGRP"
  fi
  if [ -f "$ADS_PID" ]; then
    # The group path above already handled a verified launcher. Never signal a
    # numeric launcher id again after its group has exited: the pid may be reused.
    rm -f "$ADS_PID"
  fi
  if [ -z "$pgrp" ]; then
    echo "nothing recorded for instance $IID ($ADS_PGRP / $ADS_PID absent) — nothing stopped."
    echo "Refusing to guess by process name: that is how sibling instances get killed."
  fi
  rm -f "$ADS_STARTED" "$ADS_DISPLAY" "$ADS_IDENTITIES"
  # Xvfb is a per-display shared resource, so it is reclaimed by reservation count, never by a
  # process-name scan: only when this instance was the last live user of the display, and only
  # for an X server we recorded ourselves as having created.
  xvfb_release
}

case "$CMD" in
  start) do_start ;;
  wait)  do_wait "${WAIT_TIMEOUT:-300}" ;;
  status) do_status ;;
  stop)  do_stop ;;
  logs)  tail -40 "$LOG" ;;
esac
