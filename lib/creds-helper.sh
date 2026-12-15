#!/usr/bin/env bash
# lib/creds-helper.sh - Cross-platform secure secret storage for agent-do

set -euo pipefail

AGENT_DO_CREDS_SERVICE="${AGENT_DO_CREDS_SERVICE:-agent-do}"

detect_creds_platform() {
    case "$(uname -s)" in
        Darwin) echo "macos" ;;
        Linux) echo "linux" ;;
        MINGW*|MSYS*|CYGWIN*) echo "windows" ;;
        *) echo "unknown" ;;
    esac
}

AGENT_DO_CREDS_PLATFORM="${AGENT_DO_CREDS_PLATFORM:-$(detect_creds_platform)}"

creds_python_bin() {
    if [[ -n "${AGENT_DO_PYTHON:-}" && -x "${AGENT_DO_PYTHON}" ]]; then
        printf '%s\n' "${AGENT_DO_PYTHON}"
        return 0
    fi
    printf 'python3\n'
}

normalize_secret_key() {
    local key="${1:-}"
    printf '%s' "$key" | tr '[:lower:]' '[:upper:]'
}

creds_require_explicit_if_protected() {
    local key
    key="$(normalize_secret_key "${1:-}")"
    local mode="${2:-}"
    if [[ "$key" == "OPENAI_API_KEY" && "$mode" != "explicit" && "${AGENT_DO_ALLOW_OPENAI_KEY:-0}" != "1" ]]; then
        echo "OPENAI_API_KEY requires an explicit named credential read (--reveal or AGENT_DO_ALLOW_OPENAI_KEY=1); automatic credential store access is disabled." >&2
        return 2
    fi
    return 0
}

creds_linux_env_file() {
    printf '%s' "${AGENT_DO_CREDS_FILE:-${AGENT_DO_HOME:-$HOME/.agent-do}/creds.env}"
}

creds_linux_env_op() {
    local op="$1"
    local key="${2:-}"
    local value="${3:-}"
    local env_file py_bin
    env_file="$(creds_linux_env_file)"
    py_bin="$(creds_python_bin)"

    "$py_bin" - "$op" "$env_file" "$key" "$value" <<'PY'
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

op = sys.argv[1]
env_path = Path(sys.argv[2])
target_key = sys.argv[3]
target_val = sys.argv[4]

LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$")


def decode_value(raw: str) -> str:
    if len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
        try:
            val = json.loads(raw)
            if isinstance(val, str):
                return val
        except Exception:
            return raw[1:-1]
    if len(raw) >= 2 and raw.startswith("'") and raw.endswith("'"):
        return raw[1:-1].replace("'\\''", "'")
    return raw


def check_permissions(path: Path) -> None:
    st = path.stat()
    if stat.S_IMODE(st.st_mode) & 0o077:
        sys.stderr.write(
            f"Error: refusing to read {path} with group/world permissions "
            f"({ oct(stat.S_IMODE(st.st_mode)) }); run chmod 600\n"
        )
        raise SystemExit(1)


if op == "has":
    if not env_path.is_file():
        raise SystemExit(1)
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = LINE_RE.match(line)
        if m and m.group(1).upper() == target_key:
            raise SystemExit(0)
    raise SystemExit(1)

if op == "list":
    if not env_path.is_file():
        raise SystemExit(0)
    keys = set()
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = LINE_RE.match(line)
        if m:
            keys.add(m.group(1).upper())
    for k in sorted(keys):
        print(k)
    raise SystemExit(0)

if op == "get":
    if not env_path.is_file():
        raise SystemExit(1)
    check_permissions(env_path)
    found = None
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = LINE_RE.match(line)
        if m and m.group(1).upper() == target_key:
            found = decode_value(m.group(2))
    if found is None:
        raise SystemExit(1)
    sys.stdout.write(found)
    raise SystemExit(0)

if op in ("store", "delete"):
    if op == "delete" and not env_path.is_file():
        raise SystemExit(0)
    env_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(env_path.parent, 0o700)
    except OSError:
        pass

    existing_lines = (
        env_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if env_path.is_file()
        else []
    )
    out_lines = []
    replaced = False
    encoded_line = f"{target_key}={json.dumps(target_val)}"
    for line in existing_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            out_lines.append(line)
            continue
        m = LINE_RE.match(line)
        if m and m.group(1).upper() == target_key:
            if op == "store" and not replaced:
                out_lines.append(encoded_line)
                replaced = True
            continue
        out_lines.append(line)
    if op == "store" and not replaced:
        out_lines.append(encoded_line)

    fd, tmp_name = tempfile.mkstemp(prefix=".creds.env.", dir=str(env_path.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if out_lines:
                handle.write("\n".join(out_lines) + "\n")
        os.replace(tmp_name, env_path)
        os.chmod(env_path, 0o600)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
    raise SystemExit(0)

raise SystemExit(1)
PY
}

creds_store_macos() {
    local key="$1" value="$2"
    security add-generic-password -U -s "${AGENT_DO_CREDS_SERVICE}" -a "${key}" -w "$value" 2>/dev/null || \
    security add-generic-password -s "${AGENT_DO_CREDS_SERVICE}" -a "${key}" -w "$value"
}

creds_store_linux() {
    local key="$1" value="$2"
    if [[ "${AGENT_DO_CREDS_LINUX_BACKEND:-auto}" != "file" ]] && command -v secret-tool &>/dev/null; then
        if printf '%s' "$value" | secret-tool store --label="${AGENT_DO_CREDS_SERVICE} ${key}" service "$AGENT_DO_CREDS_SERVICE" account "$key" 2>/dev/null; then
            return 0
        fi
    fi
    creds_linux_env_op store "$key" "$value"
}

creds_store_windows() {
    local key="$1" value="$2"
    AGENT_DO_CREDS_WIN_SERVICE="$AGENT_DO_CREDS_SERVICE" \
    AGENT_DO_CREDS_WIN_KEY="$key" \
    AGENT_DO_CREDS_WIN_VALUE="$value" \
    powershell.exe -NoProfile -NonInteractive -Command '
        $root = Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) ("agent-do\\creds\\" + $env:AGENT_DO_CREDS_WIN_SERVICE)
        New-Item -ItemType Directory -Force -Path $root | Out-Null
        $path = Join-Path $root ($env:AGENT_DO_CREDS_WIN_KEY + ".txt")
        $secure = ConvertTo-SecureString $env:AGENT_DO_CREDS_WIN_VALUE -AsPlainText -Force
        $encrypted = ConvertFrom-SecureString $secure
        Set-Content -Path $path -Value $encrypted
    ' >/dev/null
}

creds_store() {
    local key value
    key="$(normalize_secret_key "${1:-}")"
    value="${2:-}"
    [[ -n "$key" ]] || { echo "Error: key is required" >&2; return 1; }

    case "$AGENT_DO_CREDS_PLATFORM" in
        macos) creds_store_macos "$key" "$value" ;;
        linux) creds_store_linux "$key" "$value" ;;
        windows) creds_store_windows "$key" "$value" ;;
        *)
            echo "Error: Unsupported platform for credential storage" >&2
            return 1
            ;;
    esac
}

creds_get_macos() {
    local key="$1"
    creds_require_explicit_if_protected "$key" "${2:-}" || return $?
    security find-generic-password -s "${AGENT_DO_CREDS_SERVICE}" -a "${key}" -w 2>/dev/null
}

creds_get_linux() {
    local key="$1"
    creds_require_explicit_if_protected "$key" "${2:-}" || return $?
    local rc=1
    if [[ "${AGENT_DO_CREDS_LINUX_BACKEND:-auto}" != "file" ]] && command -v secret-tool &>/dev/null; then
        if secret-tool lookup service "$AGENT_DO_CREDS_SERVICE" account "$key" 2>/dev/null; then
            return 0
        else
            rc=$?
        fi
    fi
    if [[ -f "$(creds_linux_env_file)" ]]; then
        creds_linux_env_op get "$key"
        return $?
    fi
    return "$rc"
}

creds_get_windows() {
    local key="$1"
    creds_require_explicit_if_protected "$key" "${2:-}" || return $?
    if ! command -v powershell.exe &>/dev/null; then
        return 1
    fi
    AGENT_DO_CREDS_WIN_SERVICE="$AGENT_DO_CREDS_SERVICE" \
    AGENT_DO_CREDS_WIN_KEY="$key" \
    powershell.exe -NoProfile -NonInteractive -Command '
        $root = Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) ("agent-do\\creds\\" + $env:AGENT_DO_CREDS_WIN_SERVICE)
        $path = Join-Path $root ($env:AGENT_DO_CREDS_WIN_KEY + ".txt")
        if (-not (Test-Path $path)) { exit 1 }
        $encrypted = Get-Content -Path $path -Raw
        $secure = ConvertTo-SecureString $encrypted
        $plain = [System.Net.NetworkCredential]::new("", $secure).Password
        Write-Output $plain
    ' 2>/dev/null
}

creds_get_from_store() {
    local key
    key="$(normalize_secret_key "${1:-}")"
    [[ -n "$key" ]] || return 1
    creds_require_explicit_if_protected "$key" "${2:-}" || return $?

    case "$AGENT_DO_CREDS_PLATFORM" in
        macos) creds_get_macos "$key" "${2:-}" ;;
        linux) creds_get_linux "$key" "${2:-}" ;;
        windows) creds_get_windows "$key" "${2:-}" ;;
        *) return 1 ;;
    esac
}

creds_get() {
    local key
    key="$(normalize_secret_key "${1:-}")"
    local env_value="${!key:-}"
    if [[ -n "$env_value" ]]; then
        printf '%s' "$env_value"
        return 0
    fi
    creds_get_from_store "$key" "${2:-}"
}

creds_store_has_macos() {
    local key="$1"
    # Attributes only: never use -w/-g to probe existence or source. A
    # protected key can exist without permission to reveal its contents.
    security find-generic-password -s "$AGENT_DO_CREDS_SERVICE" -a "$key" >/dev/null 2>&1
}

creds_store_has_linux() {
    local key="$1"
    # Metadata-only attribute search: never call `secret-tool lookup` just to
    # check existence or source, so protected secrets stay locked.
    if [[ "${AGENT_DO_CREDS_LINUX_BACKEND:-auto}" != "file" ]] && command -v secret-tool &>/dev/null; then
        if secret-tool search --all service "$AGENT_DO_CREDS_SERVICE" 2>/dev/null | grep "account" | sed 's/.*= //' | grep -Fxq "$key"; then
            return 0
        fi
    fi
    if [[ -f "$(creds_linux_env_file)" ]]; then
        creds_linux_env_op has "$key" >/dev/null 2>&1
        return $?
    fi
    return 1
}

creds_store_has_windows() {
    local key="$1"
    if ! command -v powershell.exe &>/dev/null; then
        return 1
    fi
    # File-existence probe only: never read or DPAPI-decrypt the secret payload
    # when checking status or source.
    AGENT_DO_CREDS_WIN_SERVICE="$AGENT_DO_CREDS_SERVICE" \
    AGENT_DO_CREDS_WIN_KEY="$key" \
    powershell.exe -NoProfile -NonInteractive -Command '
        $root = Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) ("agent-do\\creds\\" + $env:AGENT_DO_CREDS_WIN_SERVICE)
        $path = Join-Path $root ($env:AGENT_DO_CREDS_WIN_KEY + ".txt")
        if (Test-Path $path) { exit 0 } else { exit 1 }
    ' >/dev/null 2>&1
}

creds_store_has() {
    local key
    key="$(normalize_secret_key "${1:-}")"
    [[ -n "$key" ]] || return 1
    case "$AGENT_DO_CREDS_PLATFORM" in
        macos) creds_store_has_macos "$key" ;;
        linux) creds_store_has_linux "$key" ;;
        windows) creds_store_has_windows "$key" ;;
        *) return 1 ;;
    esac
}

creds_get_source() {
    local key
    key="$(normalize_secret_key "${1:-}")"
    local env_value="${!key:-}"
    if [[ -n "$env_value" ]]; then
        printf 'env'
        return 0
    fi
    if creds_store_has "$key"; then
        printf 'store'
        return 0
    fi
    return 1
}

creds_has() {
    creds_get_source "${1:-}" >/dev/null 2>&1
}

creds_delete_macos() {
    local key="$1"
    security delete-generic-password -s "${AGENT_DO_CREDS_SERVICE}" -a "${key}" >/dev/null 2>&1 || true
}

creds_delete_linux() {
    local key="$1"
    if [[ "${AGENT_DO_CREDS_LINUX_BACKEND:-auto}" != "file" ]] && command -v secret-tool &>/dev/null; then
        secret-tool clear service "$AGENT_DO_CREDS_SERVICE" account "$key" 2>/dev/null || true
    fi
    if [[ -f "$(creds_linux_env_file)" ]]; then
        creds_linux_env_op delete "$key" >/dev/null 2>&1 || true
    fi
}

creds_delete_windows() {
    local key="$1"
    AGENT_DO_CREDS_WIN_SERVICE="$AGENT_DO_CREDS_SERVICE" \
    AGENT_DO_CREDS_WIN_KEY="$key" \
    powershell.exe -NoProfile -NonInteractive -Command '
        $root = Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) ("agent-do\\creds\\" + $env:AGENT_DO_CREDS_WIN_SERVICE)
        $path = Join-Path $root ($env:AGENT_DO_CREDS_WIN_KEY + ".txt")
        Remove-Item -Force -ErrorAction SilentlyContinue -Path $path
    ' >/dev/null 2>&1 || true
}

creds_delete() {
    local key
    key="$(normalize_secret_key "${1:-}")"
    [[ -n "$key" ]] || { echo "Error: key is required" >&2; return 1; }

    case "$AGENT_DO_CREDS_PLATFORM" in
        macos) creds_delete_macos "$key" ;;
        linux) creds_delete_linux "$key" ;;
        windows) creds_delete_windows "$key" ;;
        *) return 1 ;;
    esac
}

# dump-keychain lists acct before svce in each genp record; split on
# `keychain:` so a neighbor item's acct cannot leak. Attributes only (no -d).
creds_parse_macos_keychain_accounts() {
    local service="$1"
    awk -v target="$service" '
        /^keychain:/ { emit(); next }
        /"acct"<blob>="/ {
            line = $0
            sub(/.*"acct"<blob>="/, "", line)
            sub(/".*/, "", line)
            acct = line
            next
        }
        /"svce"<blob>="/ {
            line = $0
            sub(/.*"svce"<blob>="/, "", line)
            sub(/".*/, "", line)
            svce = line
            next
        }
        END { emit() }
        function emit() {
            if (svce == target && acct != "") print acct
            acct = ""
            svce = ""
        }
    '
}

creds_list_store_macos() {
    (
        dump="$(mktemp "${TMPDIR:-/tmp}/agent-do-creds.XXXXXX")" || {
            echo "Error: mktemp failed while enumerating macOS Keychain" >&2
            exit 1
        }
        trap 'rm -f "$dump"' EXIT
        security dump-keychain >"$dump" || {
            echo "Error: failed to enumerate macOS Keychain (security dump-keychain exited $?)" >&2
            exit 1
        }
        creds_parse_macos_keychain_accounts "$AGENT_DO_CREDS_SERVICE" <"$dump" | sort -u
    )
}

creds_list_store_linux() {
    {
        if [[ "${AGENT_DO_CREDS_LINUX_BACKEND:-auto}" != "file" ]] && command -v secret-tool &>/dev/null; then
            # Zero matches makes grep exit 1 which, under pipefail, would turn an
            # empty store into a silent failure; empty is a valid outcome.
            secret-tool search --all service "$AGENT_DO_CREDS_SERVICE" 2>/dev/null | grep "account" | sed 's/.*= //' || true
        fi
        if [[ -f "$(creds_linux_env_file)" ]]; then
            creds_linux_env_op list 2>/dev/null || true
        fi
    } | awk 'NF' | sort -u
}

creds_list_store_windows() {
    if ! command -v powershell.exe &>/dev/null; then
        echo "Error: powershell.exe not found; cannot enumerate stored secrets" >&2
        return 1
    fi
    AGENT_DO_CREDS_WIN_SERVICE="$AGENT_DO_CREDS_SERVICE" \
    powershell.exe -NoProfile -NonInteractive -Command '
        $root = Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) ("agent-do\\creds\\" + $env:AGENT_DO_CREDS_WIN_SERVICE)
        if (-not (Test-Path $root)) { exit 0 }
        Get-ChildItem -Path $root -Filter "*.txt" | ForEach-Object { $_.BaseName } | Sort-Object
    ' 2>/dev/null
}

creds_list_store() {
    case "$AGENT_DO_CREDS_PLATFORM" in
        macos) creds_list_store_macos ;;
        linux) creds_list_store_linux ;;
        windows) creds_list_store_windows ;;
        *)
            echo "Error: unsupported platform '$AGENT_DO_CREDS_PLATFORM' for creds list" >&2
            return 1
            ;;
    esac
}

creds_export_line() {
    local key value
    key="$(normalize_secret_key "${1:-}")"
    value="$(creds_get "$key" "${2:-}")" || return $?
    local py_bin
    py_bin="$(creds_python_bin)"

    "$py_bin" - "$key" "$value" <<'PY'
import shlex
import sys

key = sys.argv[1]
value = sys.argv[2]
print(f"export {key}={shlex.quote(value)}")
PY
}
