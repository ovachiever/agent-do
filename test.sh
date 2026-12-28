#!/usr/bin/env bash
# Test script for agent-do

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/bash-runtime.sh
source "$SCRIPT_DIR/lib/bash-runtime.sh"
agent_do_ensure_supported_bash "$SCRIPT_DIR/test.sh" "$@" || exit $?

resolve_test_python() {
    local candidate="" pin_file=""
    local initial_home="${AGENT_DO_HOME:-$HOME/.agent-do}"
    if [[ -n "${AGENT_DO_PYTHON:-}" ]]; then
        if [[ -x "$AGENT_DO_PYTHON" ]]; then
            printf '%s\n' "$AGENT_DO_PYTHON"
            return 0
        fi
        candidate="$(command -v "$AGENT_DO_PYTHON" 2>/dev/null || true)"
        if [[ -n "$candidate" && -x "$candidate" ]]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    fi
    for pin_file in "$initial_home/python-path" "$HOME/.agent-do/python-path"; do
        if [[ -r "$pin_file" ]]; then
            IFS= read -r candidate < "$pin_file" || candidate=""
            if [[ -n "$candidate" && -x "$candidate" ]]; then
                printf '%s\n' "$candidate"
                return 0
            fi
        fi
    done
    if [[ -x "$SCRIPT_DIR/.venv/bin/python3" ]]; then
        printf '%s\n' "$SCRIPT_DIR/.venv/bin/python3"
        return 0
    fi
    command -v python3 2>/dev/null || printf 'python3\n'
}

PYTHON_BIN="$(resolve_test_python)"
export AGENT_DO_PYTHON="$PYTHON_BIN"
_test_py_dir="$(dirname "$PYTHON_BIN")"
if [[ ":$PATH:" != *":$SCRIPT_DIR:"* ]]; then
    export PATH="$SCRIPT_DIR:$PATH"
fi
if [[ -d "$_test_py_dir" && "$_test_py_dir" != "." ]]; then
    export PATH="$_test_py_dir:$PATH"
fi
for _sys_dir in /usr/sbin /sbin; do
    if [[ -d "$_sys_dir" && ":$PATH:" != *":$_sys_dir:"* ]]; then
        export PATH="$PATH:$_sys_dir"
    fi
done
unset _test_py_dir _sys_dir

SHARD_SPEC="${AGENT_DO_TEST_SHARD:-1/1}"
TEST_JOBS="${AGENT_DO_TEST_JOBS:-1}"
ONLY_KEYS=()
SMOKE_MODE="auto"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --shard)
            SHARD_SPEC="${2:-}"
            shift 2
            ;;
        --shard=*)
            SHARD_SPEC="${1#*=}"
            shift
            ;;
        --jobs|-j)
            TEST_JOBS="${2:-}"
            shift 2
            ;;
        --jobs=*)
            TEST_JOBS="${1#*=}"
            shift
            ;;
        --only)
            if [[ -z "${2:-}" ]]; then
                echo "test.sh: --only requires a suite path or description pattern" >&2
                exit 2
            fi
            ONLY_KEYS+=("$2")
            shift 2
            ;;
        --only=*)
            ONLY_KEYS+=("${1#*=}")
            shift
            ;;
        --only-list)
            if [[ -z "${2:-}" || ! -r "${2:-}" ]]; then
                echo "test.sh: --only-list requires a readable file path" >&2
                exit 2
            fi
            while IFS= read -r _only_line || [[ -n "$_only_line" ]]; do
                _only_line="${_only_line#"${_only_line%%[![:space:]]*}"}"
                _only_line="${_only_line%"${_only_line##*[![:space:]]}"}"
                [[ -z "$_only_line" || "$_only_line" == \#* ]] && continue
                ONLY_KEYS+=("$_only_line")
            done < "$2"
            unset _only_line
            shift 2
            ;;
        --only-list=*)
            _only_file="${1#*=}"
            if [[ -z "$_only_file" || ! -r "$_only_file" ]]; then
                echo "test.sh: --only-list requires a readable file path" >&2
                exit 2
            fi
            while IFS= read -r _only_line || [[ -n "$_only_line" ]]; do
                _only_line="${_only_line#"${_only_line%%[![:space:]]*}"}"
                _only_line="${_only_line%"${_only_line##*[![:space:]]}"}"
                [[ -z "$_only_line" || "$_only_line" == \#* ]] && continue
                ONLY_KEYS+=("$_only_line")
            done < "$_only_file"
            unset _only_file _only_line
            shift
            ;;
        --smoke)
            SMOKE_MODE="always"
            shift
            ;;
        --no-smoke)
            SMOKE_MODE="never"
            shift
            ;;
        *)
            echo "test.sh: unknown argument: $1" >&2
            echo "usage: ./test.sh [--shard K/N] [--jobs J] [--only PATTERN] [--only-list FILE] [--smoke|--no-smoke]" >&2
            exit 2
            ;;
    esac
done

if [[ ! "$SHARD_SPEC" =~ ^([1-9][0-9]*)/([1-9][0-9]*)$ ]]; then
    echo "test.sh: invalid --shard '$SHARD_SPEC' (expected K/N, e.g. 1/3)" >&2
    exit 2
fi
SHARD_INDEX="${BASH_REMATCH[1]}"
SHARD_TOTAL="${BASH_REMATCH[2]}"
if (( SHARD_INDEX > SHARD_TOTAL )); then
    echo "test.sh: shard index $SHARD_INDEX exceeds total shards $SHARD_TOTAL" >&2
    exit 2
fi
if [[ ! "$TEST_JOBS" =~ ^[1-9][0-9]*$ ]]; then
    echo "test.sh: invalid --jobs '$TEST_JOBS' (expected positive integer)" >&2
    exit 2
fi

AGENT_DO="$SCRIPT_DIR/agent-do"
TEST_HOME="$(mktemp -d)"
PASS=0
FAIL=0

cleanup() {
    rm -rf "$TEST_HOME"
}
trap cleanup EXIT

export AGENT_DO_HOME="$TEST_HOME"

pass() {
    echo "  ✓ $1"
    PASS=$((PASS + 1))
}

fail() {
    echo "  ✗ $1"
    echo "    $2"
    FAIL=$((FAIL + 1))
}

check_cmd() {
    local desc="$1"
    shift
    local output
    if output=$("$@" 2>&1); then
        pass "$desc"
    else
        fail "$desc" "command failed: $*"
        echo "$output" | tail -15 | sed 's/^/      | /'
    fi
}

check_output() {
    local desc="$1"
    local pattern="$2"
    shift 2
    local output
    output=$("$@" 2>&1) || true
    if echo "$output" | grep -q "$pattern"; then
        pass "$desc"
    else
        fail "$desc" "expected pattern '$pattern', got: $(echo "$output" | head -3)"
    fi
}

check_error_output() {
    local desc="$1"
    local pattern="$2"
    shift 2
    local output rc
    output=$("$@" 2>&1); rc=$?
    if [[ $rc -eq 1 ]] && echo "$output" | grep -q "$pattern"; then
        pass "$desc"
    else
        fail "$desc" "expected exit 1 and pattern '$pattern', rc=$rc, got: $(echo "$output" | head -3)"
    fi
}

find_macos_test_python() {
    # Dependency tests use the active Python environment. The macOS integration
    # test must instead use an interpreter that owns the platform frameworks.
    local candidate=""
    for candidate in \
        "${AGENT_DO_MACOS_TEST_PYTHON:-}" \
        "$PYTHON_BIN" \
        "$(command -v python3 2>/dev/null || true)" \
        /opt/homebrew/bin/python3 \
        /usr/local/bin/python3 \
        /usr/bin/python3
    do
        [[ -n "$candidate" && -x "$candidate" ]] || continue
        if "$candidate" -c 'import AppKit, Foundation' >/dev/null 2>&1; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

SUITE_IDX=0
MATCHED_SUITES=0
RESULTS_DIR="$TEST_HOME/suite-results"
ACTIVE_PIDS=()
QUEUE_INDICES=()

RUN_SMOKE=0
if [[ "$SMOKE_MODE" == "always" ]]; then
    if (( SHARD_INDEX == 1 )); then
        RUN_SMOKE=1
    fi
elif [[ "$SMOKE_MODE" == "auto" && ${#ONLY_KEYS[@]} -eq 0 && $SHARD_INDEX -eq 1 ]]; then
    RUN_SMOKE=1
fi

suite_matches_filter() {
    local desc="$1"
    shift
    local cmd_str="$*"
    if (( ${#ONLY_KEYS[@]} == 0 )); then
        return 0
    fi
    local key
    for key in "${ONLY_KEYS[@]}"; do
        if [[ "$desc" == "$key" || "$cmd_str" == *"$SCRIPT_DIR/$key"* || "$cmd_str" == *"$key"* ]]; then
            return 0
        fi
    done
    return 1
}

flush_completed_suites() {
    local idx rc_file
    for idx in "${QUEUE_INDICES[@]+"${QUEUE_INDICES[@]}"}"; do
        rc_file="$RESULTS_DIR/$idx.rc"
        if [[ ! -f "$rc_file" || -f "$RESULTS_DIR/$idx.printed" ]]; then
            continue
        fi
        : > "$RESULTS_DIR/$idx.printed"
        local rc elapsed desc cmd_str
        read -r rc elapsed < "$rc_file"
        desc="$(cat "$RESULTS_DIR/$idx.desc")"
        cmd_str="$(cat "$RESULTS_DIR/$idx.cmd")"
        if [[ "$rc" -eq 0 ]]; then
            pass "$desc (${elapsed}s)"
        else
            fail "$desc (${elapsed}s)" "command failed: $cmd_str"
            tail -25 "$RESULTS_DIR/$idx.out" | sed 's/^/      | /'
        fi
    done
}

throttle_suite_jobs() {
    while (( ${#ACTIVE_PIDS[@]} >= TEST_JOBS )); do
        local still_running=()
        local pid
        for pid in "${ACTIVE_PIDS[@]}"; do
            if kill -0 "$pid" 2>/dev/null; then
                still_running+=("$pid")
            else
                wait "$pid" 2>/dev/null || true
            fi
        done
        if (( ${#still_running[@]} > 0 )); then
            ACTIVE_PIDS=("${still_running[@]}")
        else
            ACTIVE_PIDS=()
        fi
        flush_completed_suites
        if (( ${#ACTIVE_PIDS[@]} >= TEST_JOBS )); then
            sleep 0.2
        fi
    done
}

wait_all_suites() {
    while (( ${#ACTIVE_PIDS[@]} > 0 )); do
        local still_running=()
        local pid
        for pid in "${ACTIVE_PIDS[@]}"; do
            if kill -0 "$pid" 2>/dev/null; then
                still_running+=("$pid")
            else
                wait "$pid" 2>/dev/null || true
            fi
        done
        if (( ${#still_running[@]} > 0 )); then
            ACTIVE_PIDS=("${still_running[@]}")
            flush_completed_suites
            sleep 0.2
        else
            ACTIVE_PIDS=()
        fi
    done
    flush_completed_suites
}

run_suite() {
    local desc="$1"
    shift
    if ! suite_matches_filter "$desc" "$@"; then
        return 0
    fi
    SUITE_IDX=$((SUITE_IDX + 1))
    MATCHED_SUITES=$((MATCHED_SUITES + 1))
    if (( (SUITE_IDX - 1) % SHARD_TOTAL != SHARD_INDEX - 1 )); then
        return 0
    fi
    if (( TEST_JOBS <= 1 )); then
        check_cmd "$desc" "$@"
        return 0
    fi
    throttle_suite_jobs
    local idx="$SUITE_IDX"
    local suite_home="$TEST_HOME/suite-$idx"
    mkdir -p "$suite_home" "$RESULTS_DIR"
    printf '%s\n' "$desc" > "$RESULTS_DIR/$idx.desc"
    printf '%s\n' "$*" > "$RESULTS_DIR/$idx.cmd"
    QUEUE_INDICES+=("$idx")
    (
        local start_s=$SECONDS
        local rc=0
        AGENT_DO_HOME="$suite_home" "$@" >"$RESULTS_DIR/$idx.out" 2>&1 || rc=$?
        printf '%s %s\n' "$rc" "$((SECONDS - start_s))" > "$RESULTS_DIR/$idx.rc.tmp"
        mv -f "$RESULTS_DIR/$idx.rc.tmp" "$RESULTS_DIR/$idx.rc"
    ) &
    ACTIVE_PIDS+=("$!")
}

run_serial_suite() {
    local desc="$1"
    shift
    if ! suite_matches_filter "$desc" "$@"; then
        return 0
    fi
    SUITE_IDX=$((SUITE_IDX + 1))
    MATCHED_SUITES=$((MATCHED_SUITES + 1))
    if (( (SUITE_IDX - 1) % SHARD_TOTAL != SHARD_INDEX - 1 )); then
        return 0
    fi
    wait_all_suites
    local idx="$SUITE_IDX"
    local suite_home="$TEST_HOME/suite-$idx"
    mkdir -p "$suite_home"
    local start_s=$SECONDS
    local output
    if output=$(AGENT_DO_HOME="$suite_home" "$@" 2>&1); then
        pass "$desc ($((SECONDS - start_s))s)"
    else
        fail "$desc ($((SECONDS - start_s))s)" "command failed: $*"
        echo "$output" | tail -25 | sed 's/^/      | /'
    fi
}

echo "Testing agent-do (shard $SHARD_INDEX/$SHARD_TOTAL, jobs $TEST_JOBS)..."
echo

# Build the release binary selected by the Manna wrapper upfront so parallel
# suites and shards never race or read a stale artifact.
check_cmd "manna release binary is current" cargo build --quiet --release --manifest-path "$SCRIPT_DIR/tools/agent-manna/Cargo.toml"

if (( RUN_SMOKE == 1 )); then
    check_cmd "--help works" "$AGENT_DO" --help
    check_cmd "--list works" "$AGENT_DO" --list
    check_cmd "creds help works" "$AGENT_DO" creds --help
    check_cmd "notify help works" "$AGENT_DO" notify --help
    check_cmd "nudges stats works" "$AGENT_DO" nudges stats
    check_cmd "bootstrap --help works" "$AGENT_DO" bootstrap --help
    check_output "--status works in isolated home" "No active sessions." "$AGENT_DO" --status
    check_output "--health works" "Summary:" "$AGENT_DO" --health
    check_output "--raw executes a directory-backed tool" "agent-context" "$AGENT_DO" --raw context --help
    check_output "--offline routes iOS screenshot intent" "agent-ios screenshot" "$AGENT_DO" --offline "screenshot the iOS simulator"
    check_output "--offline routes network scan intent" "agent-network scan --port 3000" "$AGENT_DO" --offline "what's using port 3000"
    check_output "pattern matcher JSON uses iOS tool" '"tool": "ios"' "$SCRIPT_DIR/bin/pattern-matcher" --json "screenshot the iOS simulator"
    check_output "vector --help" "today" "$AGENT_DO" vector --help
    check_output "contracts validate gates bounds too" "Bounds:" "$AGENT_DO" harness contracts validate
fi

run_suite "v1.1 routing foundation tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_v11_routing.py"
run_suite "transcribe tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_transcribe.py"
run_suite "handbrake tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_handbrake.py"
run_suite "substack tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_substack.py"
run_suite "deai prose and register tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_deai.py"
run_suite "hygiene repository and leak scanner tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_hygiene.py"
run_suite "hygiene turn-manifest and stop-gate tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_hygiene_hooks.py"
run_suite "hygiene first-principles review tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_first_principles_review.py"
run_suite "ios Xcode Device Hub resolution tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_ios_device_hub.py"
run_suite "hygiene universal doc-parity and entity graph tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_hygiene_doc_parity.py"
run_suite "Two-Tier CI planner and suite coverage tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_ci_plan.py"
run_suite "design readiness and v2 CLI skeleton unit tests (no browser)" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-design/test/test_settle.py"
run_suite "design v2 init compiler, linter, and 50-archetype dealer tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-design/test/test_init.py"
run_suite "design v2 asset foundry and PNG/SVG/Wikimedia tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-design/test/test_asset.py"
run_suite "glass live source editing, undo, and source resolution tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-glass/test/test_canvas_live.py"
run_suite "glass OAuth harness verification" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-glass/test/test_glass_harness.py"
run_suite "glass core verification" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-glass/test/test_glass_core.py"
run_suite "glass pdf verification" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-glass/test/test_glass_pdf.py"
run_suite "glass excel verification" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-glass/test/test_glass_excel.py"
run_suite "glass e2e verification" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-glass/test/test_glass_e2e.py"
run_suite "design native token compiler tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-design/test/test_native_tokens.py"
run_suite "design native bridge and headless Swift self-tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-design/test/test_native_bridge.py"
run_suite "design native layout physics and fast scanner tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-design/test/test_mobile_audit.py"
run_suite "glass native CLI, edit and Undo integration tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-glass/test/test_native_e2e.py"
run_suite "AI router structured schema and Nano Banana 3 media tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_ai_router_media.py"
run_suite "touch ledger and 4-runtime UI edit tracking tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_touch_ledger.py"
run_suite "suggest AI routing tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_suggest_ai.py"
run_suite "model resolution tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_models.py"
run_suite "manna serve tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_manna_serve.py"
run_suite "install spec coherence" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_install_specs.py"
run_suite "release bootstrap and archive verification tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_release_bootstrap.py"
run_suite "runtimes registry tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_runtimes_registry.py"
run_suite "antigravity hook install tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_antigravity_hooks_install.py"
run_suite "droid hook install and runtime tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_droid_hooks.py"
run_suite "cursor cli hook install and runtime tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_cursor_cli_hooks.py"
run_suite "amp plugin hook install and runtime tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_amp_plugin_hooks.py"
run_suite "generated discovery index tests" bash "$SCRIPT_DIR/tests/test_index_generation.sh"
run_suite "zpc global read-surface tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_global.py"
run_suite "zpc position ledger tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_position.py"
run_suite "zpc auto-counsel tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_counsel_auto.py"
run_suite "zpc epistemics tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_epistemics.py"
run_suite "brief estate engine tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_brief.py"
run_suite "zpc delivery tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_delivery.py"
run_suite "zpc memory bounds tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_memory_bounds.py"
run_suite "zpc re-litigation tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_relitigate.py"
run_suite "zpc preference slice tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_preferences.py"
run_suite "zpc trigger gate and delivery tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_triggers.py"
run_suite "zpc v2 leases, sensors, curator and archival tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_v2.py"
run_suite "zpc v2 cut 1.5 curator approval and calibration tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_cut15.py"
run_suite "zpc v2 zero-startup dump and no-stop-nag tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_no_startup_or_stop_nag.py"
run_suite "zpc store-only init tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_init_store_only.py"
run_suite "zpc store walk bounds tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_zpc_store_walk.py"
run_suite "hook store resolution tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_hook_store_resolution.py"
run_suite "session-start read tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_session_start_reads.py"
run_suite "now stamp hook tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_now_stamp.py"
run_suite "prose lint, turn-watermark ledger, and stop-gate tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_prose_lint_hook.py"
run_suite "record age rendering tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_record_ages.py"
run_suite "context retrieve authority tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_context_retrieve_authority.py"
run_suite "api template tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_api_templates.py"
run_suite "supabase management tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_supabase_management.py"
run_suite "credential tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_creds.py"
run_suite "notion tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_notion.py"
run_suite "bash runtime tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_bash_runtime.py"
run_suite "dispatch tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_dispatch.py"
run_suite "auth tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_auth.py"
run_suite "auth interactive tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_auth_interactive.py"
run_suite "auth adapter tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_auth_adapters.py"
run_suite "auth provider refresh tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_auth_provider_refresh.py"
run_suite "auth email challenge tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_auth_email_challenge.py"
run_suite "auth phone challenge tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_auth_phone_challenge.py"
run_suite "auth passkey tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_auth_passkey.py"
run_suite "auth probe tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_auth_probe.py"
run_suite "email tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_email.py"
run_suite "email graph and coverage tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_email_graph.py"
run_suite "sms tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_sms.py"
macos_test_python="$(find_macos_test_python || true)"
if [[ -n "$macos_test_python" ]]; then
    macos_test_bin="$(dirname "$macos_test_python")"
    run_suite "live runtime tests" env PATH="$macos_test_bin:$PATH" "$macos_test_python" "$SCRIPT_DIR/tests/test_live.py"
else
    run_suite "live runtime tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_live.py"
fi
run_suite "appleevents tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_appleevents.py"
run_suite "spec tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_spec.py"
run_suite "resend tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_resend.py"
run_suite "render tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_render.py"
run_suite "psql tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_psql.py"
run_suite "vector tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_vector.py"
run_suite "gh tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_gh.py"
run_suite "coderabbit tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_coderabbit.py"
run_suite "ci triage tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_ci_triage.py"
run_suite "git guardrail tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_git_guardrails.py"
run_suite "git managed integration tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_git_integration.py"
run_suite "worktree binding tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_worktree_binding.py"
run_suite "worktree relocation tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_worktree_relocation.py"
run_suite "bootstrap linked worktree tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_bootstrap_worktree.py"
run_suite "hardware tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_hardware.py"
run_suite "meetings tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_meetings.py"
run_suite "harness tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_harness.py"
run_suite "quantity authority tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_quantities.py"
run_suite "manna dispatch and reap lifecycle tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_manna_dispatch.py"
run_suite "manna estate tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_manna_estate.py"
run_suite "manna reconcile liveness tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_manna_reconcile_liveness.py"
run_suite "manna reconcile track gate tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_manna_reconcile_track_gate.py"
run_suite "manna steward catalog tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_manna_steward.py"
run_suite "sessionend coord retirement tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_sessionend_coord_retirement.py"
run_suite "contracts gate tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_contracts_gate.py"
run_suite "contracts drift tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_contracts_drift.py"
run_suite "contracts audit tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_contracts_audit.py"
run_suite "bounds gate tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_bounds_gate.py"
run_suite "routing contracts tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_routing_contracts.py"
run_suite "contracts drift channel empty" "$AGENT_DO" harness contracts drift
run_suite "bounds drift clean against the authority" "$AGENT_DO" harness bounds drift
run_suite "tools reference doc in sync" "$SCRIPT_DIR/bin/gen-tools-doc" --check
run_suite "health probe tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_health_probes.py"
run_suite "hook outcome telemetry tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_hook_outcome_telemetry.py"
run_suite "global hook nonblocking tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_global_hooks_nonblocking.py"
run_suite "nudge smarts tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_nudge_smarts.py"
run_suite "notify tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_notify.py"
run_suite "slack tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_slack.py"
run_suite "coord tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_coord.py"
run_suite "coord v2 tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_coord_v2.py"
run_suite "Manna Teams protocol tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_manna_teams.py"
run_suite "coord anchor tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_coord_anchor.py"
run_suite "overseer boundary and revival tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_overseer_boundaries.py"
run_suite "launch identity preflight tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_launch_identity.py"
run_suite "antigravity lifecycle tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_antigravity_lifecycle.py"
run_suite "obsidian tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_obsidian.py"
run_suite "browser import tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_browser_import.py"
run_suite "tool regression tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_tool_regressions.py"
run_suite "release publisher contract tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_publish_release.py"
if [[ -f "$SCRIPT_DIR/tests/test_tools_first_principles.py" ]]; then
    run_suite "first-principles tool hardening tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_tools_first_principles.py"
fi
run_suite "manna unit tests" cargo test --quiet --manifest-path "$SCRIPT_DIR/tools/agent-manna/Cargo.toml"
run_suite "manna integration tests" bash "$SCRIPT_DIR/tools/agent-manna/test/integration.sh"

wait_all_suites

# Browser-backed and sub-second hook-deadline suites run serially with full
# uncontended CPU after the parallel CLI worker pool drains.
run_serial_suite "design live browser DOM line-box math tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-design/test/test_dom_line_math.py"
run_serial_suite "design live browser readiness tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-design/test/test_settle_browser.py"
run_serial_suite "glass live Shadow-DOM HUD and V3 SourceMap tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-glass/test/test_canvas.py"
run_serial_suite "design v2 63-rule rendered DOM audit and 4-runtime hook tests" "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-design/test/test_audit.py"
run_serial_suite "design v2 end-to-end cross-verb dogfood tests" env -u GOOGLE_API_KEY "$PYTHON_BIN" "$SCRIPT_DIR/tools/agent-design/test/test_e2e_v2.py"
run_serial_suite "opencode hook tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_opencode_hooks.py"
run_serial_suite "auth live-browser tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_auth_live_browser.py"
run_serial_suite "auth advance tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_auth_advance.py"
run_serial_suite "antigravity identity tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_antigravity_identity.py"
run_serial_suite "session identity inheritance tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_session_identity_inheritance.py"
run_serial_suite "browse daemon isolation tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_browse_daemon_isolation.py"
run_serial_suite "browse session default tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_browse_session_defaults.py"
run_serial_suite "prompt hook AI routing tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_prompt_hook_ai.py"
run_serial_suite "quantity write-check hook tests" "$PYTHON_BIN" "$SCRIPT_DIR/tests/test_quantity_write_check.py"

if (( ${#ONLY_KEYS[@]} > 0 && MATCHED_SUITES == 0 )); then
    fail "suite filter matched at least one suite" "no registered suites matched --only/--only-list (${ONLY_KEYS[*]})"
fi

if (( RUN_SMOKE == 1 )); then

# lib/snapshot.sh: AGENT_DO_SNAPSHOT_COMPACT=1 produces single-line JSON.
snapshot_compact_output=$(
    AGENT_DO_SNAPSHOT_COMPACT=1 bash -c "
        source '$SCRIPT_DIR/lib/snapshot.sh'
        snapshot_begin 'compact-test'
        snapshot_field 'key' 'value'
        snapshot_end
    " 2>&1
)
if [[ "$snapshot_compact_output" != *$'\n'* ]] && \
   printf '%s' "$snapshot_compact_output" | "$PYTHON_BIN" -c 'import json,sys; json.loads(sys.stdin.read())' 2>/dev/null; then
    pass "snapshot compact mode emits single-line JSON"
else
    fail "snapshot compact mode emits single-line JSON" "output: $snapshot_compact_output"
fi

# lib/snapshot.sh: snapshot_field encodes the full RFC 8259 control range
# (all of U+0000..U+001F plus backslash and double-quote) when python3 is
# available. Exercises named controls plus arbitrary control bytes (SOH, ESC,
# DEL) that the previous manual-escape implementation passed through raw.
snapshot_encode_output=$(
    bash -c '
        source "$0/lib/snapshot.sh"
        snapshot_begin encode-test
        snapshot_field tab        "$(printf "a\tb")"
        snapshot_field cr         "$(printf "a\rb")"
        snapshot_field bs         "$(printf "a\bb")"
        snapshot_field ff         "$(printf "a\fb")"
        snapshot_field lf         "$(printf "a\nb")"
        snapshot_field soh        "$(printf "a\x01b")"
        snapshot_field esc        "$(printf "a\x1bb")"
        snapshot_field del        "$(printf "a\x7fb")"
        snapshot_field unicode    "Unicode: 日本語 🌟"
        snapshot_field backslash  "C:\\Users\\ct"
        snapshot_field quote      "she said \"hi\""
        snapshot_field empty      ""
        snapshot_end
    ' "$SCRIPT_DIR" 2>&1
)
if echo "$snapshot_encode_output" | "$PYTHON_BIN" -c '
import json, sys
d = json.loads(sys.stdin.read())
# Round-trip values that include named C0 controls, arbitrary controls,
# unicode, backslash, quote, and empty string.
assert d["tab"] == "a\tb"
assert d["soh"] == "a\x01b"
assert d["esc"] == "a\x1bb"
assert d["unicode"] == "Unicode: 日本語 🌟"
assert d["empty"] == ""
' 2>/dev/null; then
    pass "snapshot_field encodes full RFC 8259 control range"
else
    fail "snapshot_field encodes full RFC 8259 control range" "invalid or wrong JSON: $snapshot_encode_output"
fi

# lib/snapshot.sh: snapshot_error encodes its message via the same path,
# so messages containing quotes, controls, or backslashes round-trip cleanly.
snapshot_error_output=$(
    bash -c '
        source "$0/lib/snapshot.sh"
        snapshot_begin err-test
        snapshot_error "boom: \"quoted\" with$(printf "\ttab")$(printf "\nlf")"
    ' "$SCRIPT_DIR" 2>&1
)
if echo "$snapshot_error_output" | "$PYTHON_BIN" -c '
import json, sys
d = json.loads(sys.stdin.read())
assert d["error"] == "boom: \"quoted\" with\ttab\nlf"
' 2>/dev/null; then
    pass "snapshot_error encodes message via JSON encoder"
else
    fail "snapshot_error encodes message via JSON encoder" "invalid or wrong JSON: $snapshot_error_output"
fi

# lib/snapshot.sh: invalid UTF-8 in one field must not poison sibling fields.
# Pre-fix behavior: a single bad-UTF-8 value caused python encoding to abort,
# the whole snapshot fell back to manual escaping, and unrelated control bytes
# in other fields silently lost their \u-escaping (and the snapshot's overall
# bytes were no longer valid UTF-8). Post-fix: the bad value is encoded via
# errors="replace" (U+FFFD substitution) and other fields keep full encoder.
snapshot_bounded_output=$(
    bash -c '
        source "$0/lib/snapshot.sh"
        snapshot_begin bounded-test
        snapshot_field ascii   "hello"
        snapshot_field ctrl    "$(printf "a\x01b")"
        snapshot_field bad     "$(printf "before\xc3\x28after")"
        snapshot_field other   "$(printf "x\x02y")"
        AGENT_DO_SNAPSHOT_COMPACT=1 snapshot_end
    ' "$SCRIPT_DIR" 2>&1
)
if printf '%s' "$snapshot_bounded_output" | "$PYTHON_BIN" -c '
import sys, json
data = sys.stdin.buffer.read()
# Snapshot output must be valid UTF-8 even when a value contains invalid bytes.
text = data.decode("utf-8")
d = json.loads(text)
# Clean fields must keep full encoder semantics (control chars escaped).
assert d["ctrl"] == "a\x01b"
assert d["other"] == "x\x02y"
# Bad-bytes field gets U+FFFD substitution; we just verify it round-trips and
# the surrounding text is intact.
assert d["bad"].startswith("before")
assert d["bad"].endswith("(after")
' 2>/dev/null; then
    pass "snapshot bad-UTF-8 field does not poison siblings"
else
    fail "snapshot bad-UTF-8 field does not poison siblings" "invalid or wrong JSON: $snapshot_bounded_output"
fi

BOOTSTRAP_PROJECT="$TEST_HOME/bootstrap-project"
mkdir -p "$BOOTSTRAP_PROJECT"
cat > "$BOOTSTRAP_PROJECT/CLAUDE.md" <<'EOF'
## agent-do Tooling

Use `agent-do context`
Use `agent-do zpc`
EOF

# --- agent-sentry ---
check_output "sentry help includes PROJECTS header" "PROJECTS" "$AGENT_DO" sentry --help
check_output "sentry help lists snapshot command" "snapshot" "$AGENT_DO" sentry --help
check_error_output "sentry unknown command exits with error" "Unknown command" "$AGENT_DO" sentry bogus-command-xyz

check_output "bootstrap recommendation detects pending work" '"needs_bootstrap": true' "$AGENT_DO" bootstrap --recommend --json --cwd "$BOOTSTRAP_PROJECT"
check_output "bootstrap ask prompt names the project root" "$BOOTSTRAP_PROJECT" "$AGENT_DO" bootstrap --recommend --json --cwd "$BOOTSTRAP_PROJECT"
check_output "bootstrap --never opts the root out" "will not be asked" "$AGENT_DO" bootstrap --never --cwd "$BOOTSTRAP_PROJECT"
check_output "opted-out root reports nothing pending" '"needs_bootstrap": false' "$AGENT_DO" bootstrap --recommend --json --cwd "$BOOTSTRAP_PROJECT"
check_output "opted-out root is flagged in JSON" '"opted_out": true' "$AGENT_DO" bootstrap --recommend --json --cwd "$BOOTSTRAP_PROJECT"
check_output "bootstrap --allow restores the offer" "may be offered" "$AGENT_DO" bootstrap --allow --cwd "$BOOTSTRAP_PROJECT"
check_output "bootstrap initializes context, zpc, and workflow" "Initialized: context, zpc, manna" "$AGENT_DO" bootstrap --cwd "$BOOTSTRAP_PROJECT"
check_cmd "bootstrap created project-local .zpc" test -d "$BOOTSTRAP_PROJECT/.zpc"
check_cmd "bootstrap created project-local .manna workflow" test -f "$BOOTSTRAP_PROJECT/.manna/workflow.yaml"
check_cmd "bootstrap created federation identity" test -f "$BOOTSTRAP_PROJECT/.manna/federation.yaml"
check_cmd "bootstrap created tracked handoff root" test -f "$BOOTSTRAP_PROJECT/.handoff/README.md"
fi

echo
echo "Results (shard $SHARD_INDEX/$SHARD_TOTAL): $PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]] || exit 1
