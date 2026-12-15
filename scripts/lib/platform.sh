#!/bin/bash
# Platform detection and cross-platform utilities
source "$(dirname "${BASH_SOURCE[0]}")/colima-network.sh"

detect_platform() {
    case "$(uname -s)" in
        Darwin*)  echo "macos" ;;
        Linux*)   echo "linux" ;;
        *)        echo "unknown" ;;
    esac
}

PLATFORM=$(detect_platform)

get_node_ip() {
    if [[ "$PLATFORM" == "macos" ]]; then
        ipconfig getifaddr en0 2>/dev/null || echo "127.0.0.1"
    else
        ip route get 1 2>/dev/null | awk '{print $7; exit}' || echo "127.0.0.1"
    fi
}

get_ram_gb() {
    if [[ "$PLATFORM" == "macos" ]]; then
        local bytes=$(sysctl -n hw.memsize 2>/dev/null)
        echo $((bytes / 1024 / 1024 / 1024))
    else
        free -g 2>/dev/null | awk '/^Mem:/{print $2}'
    fi
}

get_disk_space_gb() {
    if [[ "$PLATFORM" == "macos" ]]; then
        df -g / 2>/dev/null | awk 'NR==2{print $4}'
    else
        df / | awk 'NR==2{print int($4/1024/1024)}'
    fi
}

is_colima() {
    [[ "$PLATFORM" == "macos" ]] && command -v colima &>/dev/null && colima status &>/dev/null
}

colima_profile_status() {
    local profile="$1"
    local profile_json reported_status

    profile_json=$(env -u COLIMA_PROFILE colima list --json 2>/dev/null) || return 1
    reported_status=$(printf '%s' "$profile_json" | python3 -c '
import json, sys

raw = sys.stdin.read().strip()
if not raw:
    raise SystemExit(0)

try:
    profiles = json.loads(raw)
except json.JSONDecodeError:
    try:
        profiles = [json.loads(line) for line in raw.splitlines() if line.strip()]
    except json.JSONDecodeError as error:
        print(f"Invalid JSON from `colima list --json`: {error}", file=sys.stderr)
        raise SystemExit(1)

if isinstance(profiles, dict):
    profiles = [profiles]
if not isinstance(profiles, list):
    print("Unexpected JSON from `colima list --json`", file=sys.stderr)
    raise SystemExit(1)

for item in profiles:
    if isinstance(item, dict) and item.get("name") == sys.argv[1]:
        print(item.get("status", ""))
        break
' "$profile") || return 1

    # Lima may report Broken when its status inspection is denied, even though
    # the VM is running. A direct Colima status check resolves that ambiguity.
    if [[ "$reported_status" == Broken ]] && colima status --profile "$profile" >/dev/null 2>&1; then
        reported_status=Running
    fi
    if [[ -n "$reported_status" ]]; then
        printf '%s\n' "$reported_status"
    fi
}

detect_local_context() {
    if [[ "$PLATFORM" == "macos" ]]; then
        local profile="${COLIMA_PROFILE:-argo-remotelab}"
        if [[ "$profile" == "default" ]]; then
            echo "colima"
        else
            echo "colima-${profile}"
        fi
    else
        echo "default"
    fi
}

check_kubernetes_available() {
    kubectl cluster-info &>/dev/null 2>&1
}

# Print the kubeconfig file that holds context $1 when it is NOT in the user's own kubeconfig.
# Colima adds the lab context to ~/.kube/config when the profile starts, but other tools that rewrite that file
# (cluster-login helpers, `aws eks update-kubeconfig`, ...) can drop it while the cluster keeps running. Colima also
# leaves its working copy at ~/.kube/.colima-<profile>/colima-temp, which still has the context. The context is only
# ever read from these files; they are never modified, and the user's active context is never changed.
find_fallback_kubeconfig() {
    local context="$1"
    local profile="${COLIMA_PROFILE:-argo-remotelab}"
    local candidate
    local candidates=("${HOME}/.kube/.colima-${profile}/colima-temp")
    # Colima's default profile writes to ~/.kube/.colima/colima-temp
    [[ "$profile" == "default" ]] && candidates+=("${HOME}/.kube/.colima/colima-temp")
    for candidate in "${candidates[@]}"; do
        [[ -r "$candidate" ]] || continue
        if kubectl --kubeconfig "$candidate" config get-contexts "$context" -o name 2>/dev/null | grep -Fxq "$context"; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

switch_to_local_context() {
    local target_context
    target_context=$(detect_local_context)
    # Cleanup can skip registry access; deployments need it before changing the lab.
    if [[ "$PLATFORM" == "macos" && "${COLIMA_REGISTRY_REQUIRED:-true}" == true ]]; then
        ensure_colima_registry_access "${COLIMA_PROFILE:-argo-remotelab}" || return $?
    fi
    # Empty means "the user's own kubeconfig" (default resolution); otherwise read the context from this file.
    local source_kubeconfig=""
    if ! kubectl config get-contexts "$target_context" -o name 2>/dev/null | grep -Fxq "$target_context"; then
        if source_kubeconfig=$(find_fallback_kubeconfig "$target_context"); then
            warning "Context ${target_context} is not in your kubeconfig; using Colima's copy at ${source_kubeconfig}"
        else
            error "Local Kubernetes context ${target_context} is missing from your kubeconfig and Colima's working copy"
            error "Check the profile is running ('colima list'); restarting it ('colima stop && colima start -p ${COLIMA_PROFILE:-argo-remotelab}') re-adds the context"
            return 1
        fi
    fi

    # A minified kubeconfig keeps every command in this script, including Helm,
    # on the selected lab cluster without changing the user's active context.
    local lab_kubeconfig
    lab_kubeconfig=$(mktemp "${TMPDIR:-/tmp}/argo-remotelab-kubeconfig.XXXXXX") || return 1
    chmod 600 "$lab_kubeconfig"
    local isolated=0
    if [[ -n "$source_kubeconfig" ]]; then
        KUBECONFIG="$source_kubeconfig" kubectl config view --raw --flatten --minify --context="$target_context" > "$lab_kubeconfig" || isolated=1
    else
        kubectl config view --raw --flatten --minify --context="$target_context" > "$lab_kubeconfig" || isolated=1
    fi
    if [[ "$isolated" -ne 0 ]]; then
        rm -f "$lab_kubeconfig"
        error "Could not isolate context ${target_context}"
        return 1
    fi
    LAB_ORIGINAL_KUBECONFIG="${KUBECONFIG:-}"
    export LAB_ORIGINAL_KUBECONFIG
    export KUBECONFIG="$lab_kubeconfig"
    LAB_KUBECONFIG="$lab_kubeconfig"
    if ! kubectl cluster-info >/dev/null 2>&1; then
        rm -f "$lab_kubeconfig"
        error "Local Kubernetes context ${target_context} is unreachable"
        return 1
    fi
    log "Using isolated Kubernetes context ${target_context}"
}

log() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Colors for output (needed for log functions)
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color
