#!/usr/bin/env bash
# lib/memory.sh — Learn and Decide commands
# Sourced by agent-zpc. Do not run directly.

cmd_learn() {
    # Legacy manual diary syntax remains queryable; only explicit v2 tripwires
    # can enter sensor delivery. The daily archival pass preserves old diaries.
    local v2=false arg
    for arg in "$@"; do
        case "$arg" in
            --rule|--why|--when|--category|--lease-days|--verified-at|--expires-at|--code-anchor) v2=true ;;
        esac
    done
    if [[ "$v2" == false && $# -gt 0 && "$1" != --* ]]; then
        _learn_legacy_diary "$@"
        return $?
    fi
    ensure_zpc

    local project_root
    project_root="$(git rev-parse --show-toplevel 2>/dev/null)" || project_root="$(dirname "$ZPC_DIR")"
    python3 "$ZPC_LIB_DIR/tripwire_cli.py" "$ZPC_MEMORY_DIR/lessons.jsonl" "$project_root" "$@"
}

_learn_legacy_diary() {
    ensure_zpc

    local context="" problem="" solution="" takeaway="" tags=""
    local positionals=()

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --tags|-t) tags="$2"; shift 2 ;;
            --help|-h)
                echo "Usage: agent-zpc learn <context> <problem> <solution> <takeaway> --tags \"tag1,tag2\""
                return 0
                ;;
            *) positionals+=("$1"); shift ;;
        esac
    done

    # Assign positional args
    context="${positionals[0]:-}"
    problem="${positionals[1]:-}"
    solution="${positionals[2]:-}"
    takeaway="${positionals[3]:-}"

    # Validate required fields
    if [[ -z "$context" || -z "$problem" || -z "$solution" || -z "$takeaway" ]]; then
        die "Usage: agent-zpc learn <context> <problem> <solution> <takeaway> --tags \"tag1,tag2\""
    fi
    if [[ -z "$tags" ]]; then
        die "Tags required. Use --tags \"tag1,tag2\""
    fi

    local date_str
    date_str="$(today)"

    # Build JSON via python3
    local json_line
    json_line=$(python3 << 'PYTHON' - "$date_str" "$context" "$problem" "$solution" "$takeaway" "$tags"
import json, sys
entry = {
    "date": sys.argv[1],
    "context": sys.argv[2],
    "problem": sys.argv[3],
    "solution": sys.argv[4],
    "takeaway": sys.argv[5],
    "tags": [t.strip() for t in sys.argv[6].split(",") if t.strip()]
}
print(json.dumps(entry, ensure_ascii=False))
PYTHON
    )

    append_jsonl "$ZPC_MEMORY_DIR/lessons.jsonl" "$json_line" || return 1

    # A write is where identity gets cheap: the row just appended, and every
    # id-less row written before this existed, take the ids readers already
    # derive for them. The stored line replaces the one built above so callers
    # see the id they will need to retract it by.
    _zpc_backfill "$ZPC_MEMORY_DIR/lessons.jsonl" "les-" >/dev/null
    local stored
    stored="$(tail -n 1 "$ZPC_MEMORY_DIR/lessons.jsonl" 2>/dev/null)"
    [[ -n "$stored" ]] && json_line="$stored"
    local lesson_id
    lesson_id="$(printf '%s' "$json_line" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("id",""))' 2>/dev/null)" || lesson_id=""

    # Update global project index
    ensure_global
    local project_path
    project_path="$(dirname "$ZPC_DIR")"
    python3 << 'PYTHON' - "$ZPC_GLOBAL_DIR/project-index.jsonl" "$project_path" "$date_str"
import json, sys, os
index_file, project_path, date = sys.argv[1], sys.argv[2], sys.argv[3]
entry = {"project": project_path, "last_activity": date}
# Dedup: remove existing entry for this project, append fresh
lines = []
if os.path.exists(index_file):
    with open(index_file) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if obj.get("project") != project_path:
                    lines.append(line)
            except:
                lines.append(line)
lines.append(json.dumps(entry))
with open(index_file, "w") as f:
    f.write("\n".join(lines) + "\n")
PYTHON

    if [[ "${OUTPUT_FORMAT:-text}" == "json" ]]; then
        json_success "$json_line"
    else
        if [[ -n "$lesson_id" ]]; then
            echo "Lesson captured [$lesson_id]: $takeaway (tags: $tags)"
        else
            echo "Lesson captured: $takeaway (tags: $tags)"
        fi
    fi
}

cmd_decide() {
    ensure_zpc

    local decision="" options="" chosen="" rationale="" confidence="0.5" mode="lite" tags=""
    local positionals=()

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --options|-o) options="$2"; shift 2 ;;
            --chosen|-c) chosen="$2"; shift 2 ;;
            --rationale|-r) rationale="$2"; shift 2 ;;
            --confidence) confidence="$2"; shift 2 ;;
            --mode|-m) mode="$2"; shift 2 ;;
            --tags|-t) tags="$2"; shift 2 ;;
            --help|-h)
                echo "Usage: agent-zpc decide <problem> --options \"a,b,c\" --chosen a --rationale \"why\""
                return 0
                ;;
            *) positionals+=("$1"); shift ;;
        esac
    done

    decision="${positionals[0]:-}"

    if [[ -z "$decision" || -z "$options" || -z "$chosen" || -z "$rationale" ]]; then
        die "Usage: agent-zpc decide <problem> --options \"a,b,c\" --chosen X --rationale \"why\""
    fi

    local date_str
    date_str="$(today)"

    local json_line
    json_line=$(python3 << 'PYTHON' - "$date_str" "$decision" "$options" "$chosen" "$rationale" "$confidence" "$mode" "$tags"
import json, sys
date, decision, options_str, chosen, rationale, confidence, mode, tags_str = sys.argv[1:9]
entry = {
    "date": date,
    "decision": decision,
    "options": [o.strip() for o in options_str.split(",") if o.strip()],
    "chosen": chosen,
    "rationale": rationale,
    "confidence": float(confidence),
    "mode": mode
}
if tags_str:
    entry["tags"] = [t.strip() for t in tags_str.split(",") if t.strip()]
if mode == "full":
    entry["research"] = ""
    entry["evaluation"] = ""
    entry["confidence_justification"] = ""
print(json.dumps(entry, ensure_ascii=False))
PYTHON
    )

    append_jsonl "$ZPC_MEMORY_DIR/decisions.jsonl" "$json_line" || return 1

    _zpc_backfill "$ZPC_MEMORY_DIR/decisions.jsonl" "dec-" >/dev/null
    local stored
    stored="$(tail -n 1 "$ZPC_MEMORY_DIR/decisions.jsonl" 2>/dev/null)"
    [[ -n "$stored" ]] && json_line="$stored"
    local decision_id
    decision_id="$(printf '%s' "$json_line" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("id",""))' 2>/dev/null)" || decision_id=""

    if [[ "${OUTPUT_FORMAT:-text}" == "json" ]]; then
        json_success "$json_line"
    else
        if [[ -n "$decision_id" ]]; then
            echo "Decision logged [$decision_id]: $chosen (confidence: $confidence)"
        else
            echo "Decision logged: $chosen (confidence: $confidence)"
        fi
    fi
}

cmd_decide_batch() {
    ensure_zpc

    local input_file="" tags="" confidence="0.8"

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --file|-f) input_file="$2"; shift 2 ;;
            --tags|-t) tags="$2"; shift 2 ;;
            --confidence) confidence="$2"; shift 2 ;;
            --help|-h)
                cat << 'BATCHHELP'
Usage: agent-zpc decide-batch [--file <path>] [--tags "t1,t2"] [--confidence 0.8]

Log multiple architectural decisions in one call. Designed for the planning
phase of swarm work, where 5-15 decisions are made before agents spawn.

Input: pipe-delimited lines via stdin or --file, one decision per line:
  problem | chosen | rationale [| confidence]

Examples:
  # Pipe from stdin
  cat << 'EOF' | agent-do zpc decide-batch --tags "design-system"
  Color system | oklch dark theme | perceptual uniformity
  Type scale | Major Second 1.125 | data-dense dashboard | 0.95
  Component lib | shadcn/ui wrappers | consistent API surface
  EOF

  # From file
  agent-do zpc decide-batch --file decisions.txt --tags "architecture"

Confidence defaults to 0.8 unless specified per-line in the 4th field.
All decisions get mode: "batch" to distinguish from interactive PRAYER+BR.
BATCHHELP
                return 0
                ;;
            *) shift ;;
        esac
    done

    local lines=""
    if [[ -n "$input_file" ]]; then
        [[ -f "$input_file" ]] || die "File not found: $input_file"
        lines=$(<"$input_file")
    else
        # Read from stdin
        if [[ -t 0 ]]; then
            die "No input. Pipe decisions via stdin or use --file. Run with --help for format."
        fi
        lines=$(cat)
    fi

    [[ -z "$lines" ]] && die "No decisions provided."

    local date_str
    date_str="$(today)"

    local result
    result=$(python3 << 'PYTHON' - "$date_str" "$confidence" "$tags" "$lines"
import json, sys

date_str = sys.argv[1]
default_confidence = float(sys.argv[2])
default_tags = [t.strip() for t in sys.argv[3].split(",") if t.strip()] if sys.argv[3] else []
raw_lines = sys.argv[4]

entries = []
errors = []
for i, line in enumerate(raw_lines.strip().split("\n"), 1):
    line = line.strip()
    if not line or line.startswith("#"):
        continue
    parts = [p.strip() for p in line.split("|")]
    if len(parts) < 3:
        errors.append({"line": i, "error": f"Need at least 3 pipe-delimited fields, got {len(parts)}"})
        continue

    problem = parts[0]
    chosen = parts[1]
    rationale = parts[2]
    conf = float(parts[3]) if len(parts) > 3 and parts[3] else default_confidence

    entry = {
        "date": date_str,
        "decision": problem,
        "options": [chosen],
        "chosen": chosen,
        "rationale": rationale,
        "confidence": conf,
        "mode": "batch"
    }
    if default_tags:
        entry["tags"] = default_tags
    entries.append(entry)

print(json.dumps({"entries": [json.dumps(e, ensure_ascii=False) for e in entries], "errors": errors, "count": len(entries)}))
PYTHON
    )

    # Write entries to decisions.jsonl
    local count errors
    count=$(echo "$result" | python3 -c "import json,sys; print(json.loads(sys.stdin.read())['count'])")
    errors=$(echo "$result" | python3 -c "import json,sys; print(len(json.loads(sys.stdin.read())['errors']))")

    if [[ "$count" -gt 0 ]]; then
        python3 << 'PYTHON' - "$result" "$ZPC_MEMORY_DIR/decisions.jsonl"
import json, sys
data = json.loads(sys.argv[1])
with open(sys.argv[2], "a") as f:
    for entry_json in data["entries"]:
        f.write(entry_json + "\n")
PYTHON
        _zpc_backfill "$ZPC_MEMORY_DIR/decisions.jsonl" "dec-" >/dev/null
    fi

    if [[ "${OUTPUT_FORMAT:-text}" == "json" ]]; then
        json_result "$result"
    else
        echo "Batch logged: $count decisions"
        if [[ "$errors" -gt 0 ]]; then
            echo "  Errors: $errors lines skipped (malformed)"
            echo "$result" | python3 -c "
import json, sys
data = json.loads(sys.stdin.read())
for e in data['errors']:
    print(f\"  Line {e['line']}: {e['error']}\")
"
        fi
    fi
}
