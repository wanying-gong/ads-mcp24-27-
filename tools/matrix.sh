#!/usr/bin/env bash
# P5 regression matrix: run every gate, for every installed ADS version, in one command.
#
# Why this exists: the gates are many and each has its own flags, and "I ran them" is not
# evidence. This prints a table, appends it to work/validation/EVIDENCE.md with a timestamp, and exits
# non-zero if anything actually failed — so a green run means something and a red one names
# the gate.
#
# Use --quick for offline checks and --ads-root to select an installation.
# Use --only SUBSTRING to select checks. Exit 77 from a check means skipped.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 2

# Park the Python worker somewhere else. ADS writes de_sim.cfg / hpeesofsim.cfg into the
# worker's cwd, and our worker inherits the MCP server's cwd (stock behaviour; see
# Env::worker_cwd). Without this, a matrix run from the repo root leaves ADS droppings in
# the repository — and the next ADS run from that directory reads the previous run's
# leftovers, so gates contaminate each other. The clean-tree gate below is the tripwire.
mkdir -p "$ROOT/work/engineering"
ADS_MCP_WORKER_CWD="$(mktemp -d "$ROOT/work/engineering/matrix-cwd-XXXXXX")"
export ADS_MCP_WORKER_CWD
mkdir -p "$ADS_MCP_WORKER_CWD/gates"

QUICK=0
ONLY=""
EVIDENCE=1
ALLOW_USER_HOME=0
REQUESTED_ROOTS=()
GATE_TIMEOUT="${GATE_TIMEOUT:-1800}"
BINARY="mcp/target/debug/ads-mcp-classic"
# Use the reference executable from the installation under test.
stock_for() { python3 tools/stock_paths.py --ads-root "$1" | sed -n 's/^binary=\([^ ]*\).*/\1/p'; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --quick) QUICK=1; shift ;;
    --ads-root)
      if [[ $# -lt 2 || -z "${2:-}" || "$2" == --* ]]; then
        echo "error: --ads-root needs an installation path" >&2
        exit 2
      fi
      REQUESTED_ROOTS+=("$2"); shift 2 ;;
    --only)
      # `matrix.sh --only` with no value used to fall through as `ONLY=""`, which means "run
      # everything", and the loop then consumed arguments one at a time forever. A missing value
      # is a usage error, not a wildcard.
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "error: --only needs a gate-name substring (try --help)" >&2
        exit 2
      fi
      ONLY="$2"; shift 2 ;;
    --no-evidence) EVIDENCE=0; shift ;;
    --allow-user-home) ALLOW_USER_HOME=1; shift ;;
    -h|--help)
      printf '%s\n' 'Usage: tools/matrix.sh [--quick] [--ads-root PATH] [--only SUBSTRING] [--no-evidence] [--allow-user-home]'
      exit 0 ;;
    *) echo "unknown argument: $1 (try --help)" >&2; exit 2 ;;
  esac
done

# ------------------------------------------------------------- GUI-session candidate homes
# Restrict GUI checks to test HOME directories by default.
SESSION_HOMES=()
[[ "${ALLOW_USER_HOME}" -eq 1 ]] && SESSION_HOMES+=("$HOME")
SESSION_HOMES+=(/tmp/ads-mcp-scratch-home*)
if [[ "${ALLOW_USER_HOME}" -eq 1 ]]; then
  echo "  !! --allow-user-home: GUI-session gates may drive YOUR OWN ADS GUI under $HOME."
  echo "  !! Those gates call de.open_workspace(force=True) and run cancellable long jobs."
fi

# --------------------------------------------------------------------------- results table
ROWS=()   # "gate|version|status|detail"
N_PASS=0; N_FAIL=0; N_SKIP=0; N_MATCHED=0

run_gate() {           # run_gate <name> <version> <cmd...>
  local name="$1" ver="$2"; shift 2
  if [[ -n "$ONLY" && "$name" != *"$ONLY"* ]]; then return 0; fi
  N_MATCHED=$((N_MATCHED+1))
  local log rc detail
  log="$(mktemp)"; detail=""
  echo "▶ ${name} [${ver}]"
  # 捕获退出码不能用 `if ! cmd; then rc=$?` —— 前缀 `!` 会把管道取反后写进 $?，于是
  # 失败的命令拿到 rc=0、被记成 PASS。这里直接拿 $?，矩阵才能真报红。
  timeout "$GATE_TIMEOUT" "$@" >"$log" 2>&1; rc=$?
  # The last "N/M passed"-style line is the summary the harnesses print.
  # The character class must admit hyphens and digits: `51/51 rust-server checks passed` failed to
  # match a `[a-z ]*` pattern once the harness named itself, and the matrix row silently degraded
  # to "ok" — a count the docs quote, and that a reader uses to tell 51 assertions from 3, vanished
  # from the ledger without anyone deciding to drop it.
  # cargo test prints one "N passed" line per test binary, so the fallback below sums those instead
  # of reporting the last (often a 0-test doc-test) line.
  detail="$(grep -oE '[0-9]+/[0-9]+ [a-zA-Z0-9 -]*passed' "$log" | tail -1)"
  if [[ -z "$detail" ]]; then
    detail="$(grep -oE '[0-9]+ passed' "$log" | awk '{s+=$1} END {if (s>0) print s " passed"}')"
  fi
  if [[ -z "$detail" ]]; then
    detail="$(grep -oE '[0-9]+ protocol cases[^,]*|[0-9]+ tests?' "$log" | tail -1)"
  fi
  if [[ $rc -eq 0 ]]; then
    # A silent "PASS" is only honest if the harness's own disclosures survive. These lines are how
    # a gate says "I passed, but here is what I did not check / what I let through" — dropping them
    # into a temp log that nobody reads is how exemptions become invisible.
    local unittest_skips
    unittest_skips="$(grep -oE '^OK \(skipped=[0-9]+\)' "$log" | tail -1)"
    if [[ -n "$unittest_skips" ]]; then detail="${detail:+$detail; }$unittest_skips"; fi
    local noise
    noise="$(grep -E '^(ALLOWED-DIRTY|WARN|SKIP-BINARY|NOTE):?' "$log" 2>/dev/null | head -3)"
    if [[ -n "$noise" ]]; then
      detail="${detail:+$detail; }$(printf '%s\n' "$noise" | wc -l | tr -d ' ') disclosed note(s)"
      printf '%s\n' "$noise" | sed 's/^/      · /'
    fi
    ROWS+=("${name}|${ver}|PASS|${detail:-ok}"); N_PASS=$((N_PASS+1))
    echo "  ✓ PASS ${detail:-}"
  elif [[ $rc -eq 124 ]]; then
    ROWS+=("${name}|${ver}|FAIL|timeout after ${GATE_TIMEOUT}s"); N_FAIL=$((N_FAIL+1))
    echo "  ✗ TIMEOUT"
  elif [[ $rc -eq 77 ]]; then
    # Contract with the harnesses: 77 means "this gate could not measure anything" —
    # no corpus, no install, no registered session. That is a SKIP with a stated reason, never
    # a PASS, and not a FAIL either: an absent ADS install is a fact about the machine, not a
    # defect in the tree. The reason the harness printed (its `SKIPPED:` line) is what belongs
    # in the report; "exit 77" alone would hide why.
    local reason
    reason="$(grep -m1 '^SKIPPED:' "$log" 2>/dev/null | sed 's/^SKIPPED: *//')"
    [[ -n "$reason" ]] || reason="${detail:-declared unmeasurable (exit 77)}"
    ROWS+=("${name}|${ver}|SKIP|${reason}"); N_SKIP=$((N_SKIP+1))
    echo "  – SKIP: ${reason}"
  else
    ROWS+=("${name}|${ver}|FAIL|${detail:-exit $rc}"); N_FAIL=$((N_FAIL+1))
    echo "  ✗ FAIL (exit $rc) — last lines:"
    tail -5 "$log" | sed 's/^/      /'
  fi
  local subcheck
  while IFS= read -r subcheck; do
    [[ -n "$subcheck" ]] || continue
    ROWS+=("${name}-unmeasured|${ver}|SKIP|${subcheck#SUBCHECK-SKIP: }")
    N_SKIP=$((N_SKIP+1))
  done < <(grep '^SUBCHECK-SKIP:' "$log" || true)
  cp "$log" "/tmp/ads-mcp-matrix-last.log" 2>/dev/null
  cp "$log" "$ADS_MCP_WORKER_CWD/gates/${name}-${ver//[^[:alnum:]._-]/_}.log"
  rm -f "$log"
}

skip_gate() {          # skip_gate <name> <version> <reason>
  local name="$1" ver="$2" reason="$3"
  if [[ -n "$ONLY" && "$name" != *"$ONLY"* ]]; then return 0; fi
  N_MATCHED=$((N_MATCHED+1))
  ROWS+=("${name}|${ver}|SKIP|${reason}"); N_SKIP=$((N_SKIP+1))
  echo "▶ ${name} [${ver}]"
  echo "  – SKIP: ${reason}"
}

# --------------------------------------------------------------------------- version discovery
VERSIONS=()            # "root|stamp"
if [[ ${#REQUESTED_ROOTS[@]} -gt 0 ]]; then
  for root in "${REQUESTED_ROOTS[@]}"; do
    if [[ ! -f "$root/config/de_ver.cfg" ]]; then
      echo "error: no config/de_ver.cfg under requested ADS installation: $root" >&2
      exit 2
    fi
  done
else
  REQUESTED_ROOTS=(/usr/local/ADS* /opt/ADS*)
fi
for root in "${REQUESTED_ROOTS[@]}"; do
  [[ -f "$root/config/de_ver.cfg" ]] || continue
  root="$(realpath "$root")"
  if ! stamp="$(python3 -B -c 'import sys; from pathlib import Path; from tools.discover_ads import installation_metadata; print(installation_metadata(Path(sys.argv[1]))[0])' "$root")"; then
    echo "error: invalid ADS build in $root/config/de_ver.cfg" >&2
    exit 2
  fi
  duplicate=0
  for entry in "${VERSIONS[@]}"; do [[ "${entry%%|*}" == "$root" ]] && duplicate=1; done
  [[ "$duplicate" -eq 1 ]] || VERSIONS+=("$root|$stamp")
done
if [[ ${#VERSIONS[@]} -eq 0 ]]; then
  echo "no ADS installation with config/de_ver.cfg found under /usr/local/ADS* — only offline gates will run" >&2
fi

live_session_for_root() {   # echo "<home> <pid>" for a registered, live session of this root
  local root="$1" home rec pid exe
  for home in "${SESSION_HOMES[@]}"; do
    [[ -d "$home/hpeesof/de/sessions" ]] || continue
    for rec in "$home"/hpeesof/de/sessions/*.json; do
      [[ -f "$rec" ]] || continue
      pid="$(sed -n 's/.*"pid"[[:space:]]*:[[:space:]]*\([0-9]\+\).*/\1/p' "$rec" | head -1)"
      [[ -n "$pid" ]] || continue
      [[ -d "/proc/$pid" ]] || continue
      exe="$(readlink -f "/proc/$pid/exe" 2>/dev/null || true)"
      [[ "$exe" == "$root/bin/hpeesofde" ]] && { echo "$home $pid"; return 0; }
    done
  done
  return 1
}

echo "== ADS MCP regression matrix =="
echo "   controller: $$"
echo "   repo:    $ROOT"
echo "   logs:    $ADS_MCP_WORKER_CWD/gates"
echo "   binary:  ${BINARY} ($([[ -f "$BINARY" ]] && echo present || echo MISSING))"
echo "   versions: ${#VERSIONS[@]} installed"
for v in "${VERSIONS[@]}"; do echo "     - ${v%%|*}  (stamp ${v##*|})"; done
echo

# Older ADS interpreters need external public transport dependencies. Reuse the
# source packager's prepared directory without changing the ADS installation.
dependencies="${ADS_MCP_BRIDGE_DEPENDENCIES:-$ROOT/work/runtime-dependencies}"
if [[ -f "$dependencies/rpyc/__init__.py" ]]; then
  dependencies="$(realpath "$dependencies")"
  export ADS_MCP_BRIDGE_DEPENDENCIES="$dependencies"
  export PYTHONPATH="$dependencies${PYTHONPATH:+:$PYTHONPATH}"
fi

# --------------------------------------------------------------------------- build first
if [[ ! -f "$BINARY" ]]; then
  echo "building $BINARY …"
  (cd mcp && cargo build 2>&1 | tail -3)
fi

# --------------------------------------------------------------------------- offline gates
run_gate "rust-fmt"      "-" bash -c "cd mcp && cargo fmt -- --check"
run_gate "rust-clippy"   "-" bash -c "cd mcp && cargo clippy --all-targets -- -D warnings"
run_gate "rust-tests"    "-" bash -c "cd mcp && cargo test"
run_gate "python-tests"  "-" python3 -m unittest discover -s tests
run_gate "server-offline" "-" python3 tools/verify_rust_server.py
# 文档不许锈:引用不存在的文件、没文档的门、README 与 matrix.sh 不一致,全部在这拦。
# 不读 ADS、不碰许可,所以和格式/lint 同属离线门;文档比代码先锈,放进矩阵才能在一次
# 长矩阵里尽早告诉你“说明书已经不对了”。
run_gate "docs-links"    "-" python3 tools/verify_docs_links.py
run_gate "source-distribution" "-" python3 tools/export_source.py --check-only
run_gate "public-projection" "-" python3 tools/verify_public_projection.py --report "$ADS_MCP_WORKER_CWD/gates/public-projection.json"
# The user explicitly authorized project-local engineering workspaces. Keep this
# exemption narrow and visible; all other locations retain the strict check.
allowed_test_artifacts='work/engineering/*'
run_gate "clean-tree"    "-" python3 tools/verify_clean_tree.py --allow-dirty "$allowed_test_artifacts" --report "$ADS_MCP_WORKER_CWD/gates/clean-tree.json"

if [[ $QUICK -eq 1 ]]; then
  echo; echo "(--quick: ADS-dependent gates skipped)"
else
  # ------------------------------------------------------------------------- per version
  for entry in "${VERSIONS[@]}"; do
    root="${entry%%|*}"; stamp="${entry##*|}"
    corpus="corpus/$stamp"

    if [[ -f "$corpus/index.db" ]]; then
      run_gate "docs-parity" "$stamp" python3 tools/verify_docs_parity.py --ads-root "$root"
      run_gate "docs-contract" "$stamp" env ADS_MCP_CORPUS="$ROOT/$corpus" ADS_MCP_REQUIRE_CORPUS=1 \
        cargo test --manifest-path mcp/Cargo.toml -p ads-mcp-classic --test docs_contract -- --nocapture
      run_gate "search-ranking" "$stamp" python3 tools/verify_search_ranking.py --corpus "$corpus" \
        --report "$ADS_MCP_WORKER_CWD/gates/search-ranking-$stamp.json"
      run_gate "search-quality" "$stamp" python3 tools/verify_search_quality.py --corpus "$corpus" \
        --report "$ADS_MCP_WORKER_CWD/gates/search-quality-$stamp.json"
      run_gate "search-formats" "$stamp" python3 tools/verify_search_formats.py --corpus "$corpus" \
        --report "$ADS_MCP_WORKER_CWD/gates/search-formats-$stamp.json"
      # Ratchet, not a pass list: full parity with the official 829-page surface is work in
      # progress, and a permanently red gate is a gate nobody reads.
      # Pinning today's served count still breaks the build the moment coverage goes backwards.
      want_served=0
      case "$stamp" in
        650.shp) want_served=829 ;;
        641.update2.1) want_served=793 ;;
      esac
      if [[ "$want_served" -gt 0 ]]; then
        run_gate "docs-coverage" "$stamp" python3 tools/verify_docs_coverage.py \
          --corpus "$corpus" --min-served "$want_served"
      else
        skip_gate "docs-coverage" "$stamp" "no calibrated native-page reference for this build; installed-document round trips are checked by docs-parity"
      fi
    else
      skip_gate "docs-contract" "$stamp" "no corpus for $stamp"
      skip_gate "docs-parity" "$stamp" "no corpus for $stamp — run: python3 tools/build_docs_corpus.py --ads-root $root"
      skip_gate "search-ranking" "$stamp" "no corpus for $stamp — run: python3 tools/build_docs_corpus.py --ads-root $root"
      skip_gate "search-quality" "$stamp" "no corpus for $stamp"
      skip_gate "search-formats" "$stamp" "no corpus for $stamp"
      skip_gate "docs-coverage" "$stamp" "no corpus for $stamp — run: python3 tools/build_docs_corpus.py --ads-root $root"
    fi

    if [[ -f "$root/bin/ads-mcp" && -f "$root/mcp/de/manifest.bin" ]]; then
      run_gate "native-docs" "$stamp" env HPEESOF_DIR="$root" ADS_MCP_RUN_NATIVE_DOCS_TESTS=1 \
        python3 -m unittest discover -s tests -p test_native_docs_backend.py -v
    else
      skip_gate "native-docs" "$stamp" "this installation has no native MCP documentation service"
    fi

    bundled="$(python3 -c 'import sys; from pathlib import Path; sys.path.insert(0,"tools"); from setup_runtime import bundled_python; print(bundled_python(Path(sys.argv[1])))' "$root" 2>/dev/null || true)"
    if [[ -n "$bundled" && -x "$bundled" ]]; then
      run_gate "python-version-tests" "$stamp" "$bundled" tools/run_developer_tests.py \
        --dependencies "$ROOT/work/developer-dependencies/$stamp"
      run_gate "transport-runtime" "$stamp" env HPEESOF_DIR="$root" \
        LD_LIBRARY_PATH="$root/lib/linux_x86_64:$root/bin:${LD_LIBRARY_PATH:-}" \
        ADS_MCP_RUN_TRANSPORT_TESTS=1 "$bundled" -m unittest discover -s tests -p test_runtime_compat.py
      run_gate "remote-deadline" "$stamp" python3 tools/compare_remote_deadline.py \
        --ads-root "$root" --expect-native-timeout \
        --report "$ADS_MCP_WORKER_CWD/gates/remote-deadline-$stamp.json"
      # Authored guides must be true: every API they name must be in the corpus and every
      # code block must run in a real ADS session (tools/check_guide_examples.py).
      # --ads-root 必须跟着版本走：只给 ADS_MCP_PYTHON 不给 root，门会拿 2027 的 HPEESOF_DIR
      # 配 2026 的解释器（曾经把 18 篇 guide 一起报假红）。
      run_gate "guide-examples" "$stamp" env ADS_MCP_PYTHON="$bundled" \
        python3 tools/check_guide_examples.py --ads-root "$root" docs_corpus/guides/*/*.md
      run_gate "server-live-provider" "$stamp" python3 tools/verify_rust_server.py \
        --provider-python "$bundled"
      run_gate "headless-local-session" "$stamp" python3 tools/verify_local_session.py --ads-root "$root"
    else
      skip_gate "python-version-tests" "$stamp" "no bundled Python found under $root"
      skip_gate "remote-deadline" "$stamp" "no bundled Python found under $root"
      skip_gate "transport-runtime" "$stamp" "no bundled Python found under $root"
      skip_gate "guide-examples" "$stamp" "no bundled Python found under $root"
      skip_gate "server-live-provider" "$stamp" "no bundled interpreter at $root/tools/python/bin/python3"
      skip_gate "headless-local-session" "$stamp" "no bundled interpreter at $root/tools/python/bin/python3"
    fi

    stock_bin="$(stock_for "$root")"
    if [[ -d "$root/mcp/de" && -n "$stock_bin" && -x "$stock_bin" ]]; then
      run_gate "protocol-matrix" "$stamp" python3 tools/verify_protocol_matrix.py --stock --ads-root "$root"
      run_gate "feature-parity" "$stamp" python3 tools/verify_feature_parity.py --stock --ads-root "$root"
      run_gate "session-loss-vs-stock" "$stamp" python3 tools/verify_lost_session.py --stock --ads-root "$root"
    else
      why="no $root/mcp/de (stock corpus) or no stock ads-mcp for $root — stock side is skipped, not failed"
      skip_gate "protocol-matrix" "$stamp" "$why"
      skip_gate "feature-parity" "$stamp" "$why"
      run_gate "session-loss" "$stamp" python3 tools/verify_lost_session.py --ads-root "$root"
    fi

    if sess="$(live_session_for_root "$root")"; then
      home="${sess%% *}"; pid="${sess##* }"
      # The gate must not depend on an operator having opened a workspace by hand: a
      # headless DE started with --ws does NOT end up with one open (its session record
      # shows workspace_path: ""), which used to fail the workspace_summary check with a
      # message that looked like a server defect. verify_session creates and opens a real
      # workspace over MCP instead — which also exercises open_workspace on the Qt main
      # thread, something the old "assume one is open" path never covered.
      ws="$(mktemp -d "$ROOT/work/engineering/registered-gui-XXXXXX")/verification_wrk"
      run_gate "gui-session" "$stamp" python3 tools/verify_session.py --home "$home" \
        --expect-pid "$pid" --ads "$root" --open-workspace "$ws"
      run_gate "cancellation" "$stamp" python3 tools/verify_cancellation.py --session "$pid" --home "$home" --ads-root "$root"
    else
      skip_gate "gui-session" "$stamp" "no registered live session for $root (addon not in this HOME; see docs/DEVELOPMENT.md)"
      skip_gate "cancellation" "$stamp" "needs a registered live GUI session"
    fi
  done
fi

# --------------------------------------------------------------------------- report
echo
echo "| gate | version | status | detail |"
echo "|---|---|---|---|"
for row in "${ROWS[@]}"; do
  IFS='|' read -r g v st d <<< "$row"
  echo "| $g | $v | $st | $d |"
done
echo
echo "PASS=$N_PASS FAIL=$N_FAIL SKIP=$N_SKIP"

# A matrix that ran nothing is not a pass. A typo in --only used to print
# "PASS=0 FAIL=0 SKIP=0" and exit 0, which is the most misleading green there is: CI saw a
# successful verification run whose real content was zero checks.
if [[ $N_MATCHED -eq 0 ]]; then
  echo "error: no gate matched (ONLY='${ONLY}'). Nothing was verified — this is not a pass." >&2
  exit 1
fi

if [[ $EVIDENCE -eq 1 ]]; then
  mkdir -p "$ROOT/work/validation"
  {
    echo
    echo "## Matrix run $(date -u '+%Y-%m-%dT%H:%M:%SZ') ($(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo 'no-git'), $(rustc --version 2>/dev/null))"
    echo
    echo "| gate | version | status | detail |"
    echo "|---|---|---|---|"
    for row in "${ROWS[@]}"; do IFS='|' read -r g v st d <<< "$row"; echo "| $g | $v | $st | $d |"; done
    echo
    echo "PASS=$N_PASS FAIL=$N_FAIL SKIP=$N_SKIP"
  } >> "$ROOT/work/validation/EVIDENCE.md"
  echo "appended to work/validation/EVIDENCE.md"
fi

[[ $N_FAIL -eq 0 ]] || exit 1
exit 0
