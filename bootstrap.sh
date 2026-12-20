#!/usr/bin/env bash
# bootstrap.sh - Zero-compiler installer and updater for full agent-do.
# Compatible with macOS stock Bash 3.2 and Linux shells.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/ovachiever/agent-do/main/bootstrap.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/ovachiever/agent-do/main/bootstrap.sh | bash -s -- --register-hooks
#
# Behavior:
#   1. If ~/.agent-do/install-path already points to a live Git checkout, updates
#      that checkout in place (git pull --ff-only) instead of replacing it.
#   2. Ensures GNU Bash 4.4+ is available (via Homebrew or precompiled ~/.local/bin/bash).
#   3. Downloads the SHA-256 verified prebuilt full agent-do release archive
#      (manna-core precompiled; zero Rust/cargo required; Playwright deferred to first browser run).
#   4. Runs install.sh --lazy-browsers to wire ~/.local/bin/agent-do, Python deps, and runtime hooks.

set -euo pipefail

REPO_SLUG="${AGENT_DO_RELEASE_REPO:-ovachiever/agent-do}"
GITHUB_BASE="${AGENT_DO_GITHUB_BASE:-https://github.com}"
AGENT_DO_HOME="${AGENT_DO_HOME:-$HOME/.agent-do}"
INSTALL_DIR="${AGENT_DO_INSTALL_DIR:-$AGENT_DO_HOME/release}"
REQUESTED_VERSION="${AGENT_DO_VERSION:-latest}"
FORCE_RELEASE="no"
FORWARD_ARGS=()
HAS_REGISTER_FLAG="no"

while [ $# -gt 0 ]; do
    case "$1" in
        --version)
            shift
            REQUESTED_VERSION="${1:-latest}"
            ;;
        --version=*)
            REQUESTED_VERSION="${1#--version=}"
            ;;
        --install-dir)
            shift
            INSTALL_DIR="${1:-}"
            ;;
        --install-dir=*)
            INSTALL_DIR="${1#--install-dir=}"
            ;;
        --force-release)
            FORCE_RELEASE="yes"
            ;;
        --register-hooks|--print-only)
            HAS_REGISTER_FLAG="yes"
            FORWARD_ARGS+=("$1")
            ;;
        -h|--help)
            sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            FORWARD_ARGS+=("$1")
            ;;
    esac
    shift
done

# Default piped / non-interactive bootstrap to --register-hooks so 1-click and
# curl-pipe installs finish completely ready without dropping hooks silently.
if [ "$HAS_REGISTER_FLAG" = "no" ]; then
    FORWARD_ARGS+=("--register-hooks")
fi

log_step() { printf '\n==> %s\n' "$*"; }
log_ok()   { printf '  [ok] %s\n' "$*"; }
log_err()  { printf 'error: %s\n' "$*" >&2; }

sha256_file() {
    if command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    elif command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    else
        python3 - "$1" <<'PY'
import hashlib, pathlib, sys
print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())
PY
    fi
}

bash_is_modern() {
    local candidate="${1:-}"
    [ -x "$candidate" ] || return 1
    "$candidate" -c '
major=${BASH_VERSINFO[0]:-0}
minor=${BASH_VERSINFO[1]:-0}
(( major > 4 || (major == 4 && minor >= 4) ))
' >/dev/null 2>&1
}

find_modern_bash() {
    local c=""
    for c in \
        "${AGENT_DO_BASH:-}" \
        "$(command -v bash 2>/dev/null || true)" \
        /opt/homebrew/bin/bash \
        /usr/local/bin/bash \
        /home/linuxbrew/.linuxbrew/bin/bash \
        /run/current-system/sw/bin/bash \
        "$HOME/.local/bin/bash"
    do
        if [ -n "$c" ] && bash_is_modern "$c"; then
            printf '%s\n' "$c"
            return 0
        fi
    done
    return 1
}

ensure_modern_bash() {
    local found=""
    if found="$(find_modern_bash)"; then
        printf '%s\n' "$found"
        return 0
    fi

    log_step "Provisioning GNU Bash 4.4+ runtime"
    if command -v brew >/dev/null 2>&1; then
        brew install --quiet bash >&2
        if found="$(find_modern_bash)"; then
            log_ok "Installed GNU Bash via Homebrew ($found)"
            printf '%s\n' "$found"
            return 0
        fi
    fi

    local mm_arch=""
    case "$(uname -s)-$(uname -m)" in
        Darwin-arm64|Darwin-aarch64) mm_arch="osx-arm64" ;;
        Darwin-x86_64) mm_arch="osx-64" ;;
        Linux-x86_64) mm_arch="linux-64" ;;
        Linux-aarch64|Linux-arm64) mm_arch="linux-aarch64" ;;
        *)
            log_err "GNU Bash 4.4+ is required. Install bash via your package manager and re-run."
            return 1
            ;;
    esac

    local mm_tmp=""
    local bash_env="$AGENT_DO_HOME/bash-env"
    mm_tmp="$(mktemp -d "${TMPDIR:-/tmp}/agent-do-mm.XXXXXX")"
    curl -fsSL "https://micro.mamba.pm/api/micromamba/${mm_arch}/latest" | tar -xj -C "$mm_tmp" bin/micromamba
    rm -rf "$bash_env"
    "$mm_tmp/bin/micromamba" create -y -q -p "$bash_env" -c conda-forge --override-channels bash >&2
    rm -rf "$mm_tmp"
    mkdir -p "$HOME/.local/bin"
    ln -sf "$bash_env/bin/bash" "$HOME/.local/bin/bash"
    if found="$(find_modern_bash)"; then
        log_ok "Installed precompiled GNU Bash ($found)"
        printf '%s\n' "$found"
        return 0
    fi
    log_err "GNU Bash 4.4+ installation did not produce a usable binary."
    return 1
}

detect_platform() {
    case "$(uname -s)-$(uname -m)" in
        Darwin-arm64|Darwin-aarch64|Darwin-x86_64)
            printf 'macos-universal\n'
            ;;
        Linux-x86_64)
            printf 'linux-x86_64\n'
            ;;
        Linux-aarch64|Linux-arm64)
            printf 'linux-arm64\n'
            ;;
        *)
            log_err "Unsupported OS/architecture: $(uname -s)-$(uname -m)"
            return 1
            ;;
    esac
}

resolve_release_tag() {
    if [ "$REQUESTED_VERSION" != "latest" ]; then
        printf '%s\n' "$REQUESTED_VERSION"
        return 0
    fi
    if [[ "$GITHUB_BASE" == file://* ]]; then
        local latest_file="${GITHUB_BASE#file://}/$REPO_SLUG/releases/latest-tag"
        if [ -f "$latest_file" ]; then
            tr -d '[:space:]' < "$latest_file"
            printf '\n'
            return 0
        fi
    fi
    # Follow GitHub's HTML /releases/latest redirect to avoid 60/hr unauthenticated API rate limits.
    local effective_url=""
    effective_url="$(curl -fsSLI -o /dev/null -w '%{url_effective}' "$GITHUB_BASE/$REPO_SLUG/releases/latest")" || {
        log_err "Unable to resolve latest release from $GITHUB_BASE/$REPO_SLUG/releases/latest"
        return 1
    }
    local tag="${effective_url##*/}"
    if [ -z "$tag" ] || [ "$tag" = "latest" ] || [ "$tag" = "releases" ]; then
        log_err "No published release tag found at $effective_url"
        return 1
    fi
    printf '%s\n' "$tag"
}

MODERN_BASH="$(ensure_modern_bash)"

# 1. Preserve existing developer Git checkouts (never hijack a live repo).
BREADCRUMB="$AGENT_DO_HOME/install-path"
if [ "$FORCE_RELEASE" != "yes" ] && [ -r "$BREADCRUMB" ]; then
    EXISTING_DIR="$(head -n 1 "$BREADCRUMB" | tr -d '\r')"
    if [ -n "$EXISTING_DIR" ] && [ -d "$EXISTING_DIR/.git" ] && [ -f "$EXISTING_DIR/install.sh" ]; then
        log_step "Existing Git checkout detected at $EXISTING_DIR; updating in place"
        if command -v git >/dev/null 2>&1; then
            git -C "$EXISTING_DIR" pull --ff-only || log_err "git pull --ff-only skipped (local changes or branch); running installer on current tree"
        fi
        exec "$MODERN_BASH" "$EXISTING_DIR/install.sh" --lazy-browsers ${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}
    fi
fi

# 2. Download and verify prebuilt full agent-do release archive.
PLATFORM="$(detect_platform)"
TAG="$(resolve_release_tag)"
ARCHIVE_NAME="agent-do-${TAG}-${PLATFORM}.tar.gz"
DOWNLOAD_BASE="$GITHUB_BASE/$REPO_SLUG/releases/download/$TAG"

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/agent-do-bootstrap.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT

log_step "Downloading prebuilt full agent-do ($TAG, $PLATFORM)"
curl -fsSL "$DOWNLOAD_BASE/$ARCHIVE_NAME" -o "$WORK_DIR/$ARCHIVE_NAME"

EXPECTED_SHA=""
if curl -fsSL "$DOWNLOAD_BASE/SHA256SUMS" -o "$WORK_DIR/SHA256SUMS" 2>/dev/null; then
    EXPECTED_SHA="$(awk -v name="$ARCHIVE_NAME" '$2 == name || $2 == ("*" name) {print $1; exit}' "$WORK_DIR/SHA256SUMS")"
fi
if [ -z "$EXPECTED_SHA" ] && curl -fsSL "$DOWNLOAD_BASE/${ARCHIVE_NAME}.sha256" -o "$WORK_DIR/${ARCHIVE_NAME}.sha256" 2>/dev/null; then
    EXPECTED_SHA="$(awk '{print $1; exit}' "$WORK_DIR/${ARCHIVE_NAME}.sha256")"
fi
if ! printf '%s' "$EXPECTED_SHA" | grep -Eq '^[0-9a-fA-F]{64}$'; then
    log_err "Missing or malformed SHA-256 checksum receipt for $ARCHIVE_NAME at $DOWNLOAD_BASE"
    exit 1
fi

ACTUAL_SHA="$(sha256_file "$WORK_DIR/$ARCHIVE_NAME")"
if [ "$(printf '%s' "$ACTUAL_SHA" | tr 'A-F' 'a-f')" != "$(printf '%s' "$EXPECTED_SHA" | tr 'A-F' 'a-f')" ]; then
    log_err "SHA-256 mismatch for $ARCHIVE_NAME (expected $EXPECTED_SHA, got $ACTUAL_SHA)"
    exit 1
fi
log_ok "Verified SHA-256 ($ACTUAL_SHA)"

# 3. Extract and atomically swap into INSTALL_DIR.
mkdir -p "$WORK_DIR/unpacked" "$(dirname "$INSTALL_DIR")"
tar -xzf "$WORK_DIR/$ARCHIVE_NAME" -C "$WORK_DIR/unpacked"
if [ ! -f "$WORK_DIR/unpacked/agent-do/install.sh" ]; then
    log_err "Archive $ARCHIVE_NAME did not contain agent-do/install.sh"
    exit 1
fi

STAGED_DEST="${INSTALL_DIR}.staging.$$"
OLD_DEST="${INSTALL_DIR}.old.$$"
rm -rf "$STAGED_DEST" "$OLD_DEST"
mv "$WORK_DIR/unpacked/agent-do" "$STAGED_DEST"
if [ -e "$INSTALL_DIR" ]; then
    mv "$INSTALL_DIR" "$OLD_DEST"
fi
mv "$STAGED_DEST" "$INSTALL_DIR"
rm -rf "$OLD_DEST"
log_ok "Installed release runtime at $INSTALL_DIR"

# 4. Wire symlink, Python runtime, and agent hooks (zero Rust compile, lazy browsers).
"$MODERN_BASH" "$INSTALL_DIR/install.sh" --lazy-browsers ${FORWARD_ARGS[@]+"${FORWARD_ARGS[@]}"}
