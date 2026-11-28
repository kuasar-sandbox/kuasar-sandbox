#!/usr/bin/env bash
# Platform-owned external tools, built only from fixed owner and upstream inputs.
# kuasar-helper-selection: positional-v1
set -euo pipefail
[ "$#" -ge 2 ] || { echo 'usage: build-platform-helpers.sh ARCH OUTPUT [HELPER ...]' >&2; exit 2; }
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
case "$1" in x86_64) go_arch=amd64 ;; aarch64) go_arch=arm64 ;; *) exit 2 ;; esac
output="$2"
shift 2
[ "$#" -gt 0 ] || set -- zot versitygw node-infra-guest node-infra-xproxy node-infra-xconductor
declare -A selected=()
for helper in "$@"; do
    case "$helper" in zot|versitygw|node-infra-guest|node-infra-xproxy|node-infra-xconductor) ;; *) exit 2 ;; esac
    [ -z "${selected[$helper]:-}" ] || exit 2
    selected[$helper]=1
done
wants() { [ -n "${selected[$1]:-}" ]; }
: "${KUASAR_WORKSPACE_ROOT:?provide the admitted owner workspace}"
: "${KUASAR_BUILD_JOBS:?provide the helper build budget}"
[[ "$KUASAR_BUILD_JOBS" =~ ^[1-9][0-9]*$ ]] || exit 2
# The generic builder has verified the complete owner root and declaration.
# Never consult host helper overrides, PATH binaries or another source ref.
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work"/{bin,tarballs,tmp}
source "$ROOT/ci/hosted/bootstrap.sh"
pins="$ROOT/release/inputs/helper-tools.yaml"
if wants versitygw; then
    owner="$KUASAR_WORKSPACE_ROOT/guest-runtime"
    [ -f "$owner/native-deps/deps/build-versitygw.sh" ] \
        || { echo 'missing admitted guest-runtime build entry' >&2; exit 1; }
    versity_version=$(jq -er .versitygw_version "$pins")
    digest=$(jq -er .versitygw_sha256 "$pins")
    [[ "$versity_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && "$digest" =~ ^[0-9a-f]{64}$ ]]
    archive="$work/tarballs/versitygw-$versity_version.tar.gz"
    download "https://codeload.github.com/versity/versitygw/tar.gz/refs/tags/v$versity_version" "$archive" "$digest"
    bash "$ROOT/ci/integration/materialize-source.sh" "$archive" "$work/versitygw"
    touch "$work/versitygw/.extracted"
    BINDIR="$work/bin" BUILD_DIR="$work/build" TARBALL_CACHE="$work/tarballs" TMPDIR="$work/tmp" \
        VERSITYGW_SRC="$work/versitygw" VERSITYGW_TARBALL="$archive" VERSITYGW_TARBALL_SHA256="$digest" \
        VERSITYGW_GOFLAGS="-mod=mod -p=$KUASAR_BUILD_JOBS" GOMAXPROCS="$KUASAR_BUILD_JOBS" GO_ARCH="$go_arch" \
        bash "$owner/native-deps/deps/build-versitygw.sh"
    install -m 0755 "$work/bin/versitygw" "$output/versitygw"
fi
if wants zot; then
    zot_version=$(jq -er .zot_version "$pins")
    [[ "$zot_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
    asset="zot-linux-$go_arch-minimal"
    url=https://github.com/project-zot/zot/releases/download/v$zot_version
    curl --fail --location --silent --show-error --connect-timeout 20 --max-time 600 \
        "$url/checksums.sha256.txt" -o "$work/checksums"
    expected="$(awk -v name="$asset" '{entry=$2; sub(/^\*/, "", entry); if (entry == name) print $1}' "$work/checksums")"
    download "$url/$asset" "$work/bin/zot" "$expected"
    install -m 0755 "$work/bin/zot" "$output/zot"
fi

# Native node-infra fixtures use the admitted component SDK and are delivered
# as helpers. Runtime-only E2E never compiles customer extensions or guest code.
export GOOS=linux GOARCH="$go_arch" CGO_ENABLED=0 GOMAXPROCS="$KUASAR_BUILD_JOBS"
if wants node-infra-guest; then
    GOWORK=off go build -p "$KUASAR_BUILD_JOBS" -trimpath -o "$output/node-infra-guest" \
        "$ROOT/test/e2e/platform/helpers/guest/main.go"
fi
fixtures=()
for component in xproxy xconductor; do
    if wants "node-infra-$component"; then fixtures+=("$component"); fi
done
if [ "${#fixtures[@]}" -gt 0 ]; then
    orchestrator="$KUASAR_WORKSPACE_ROOT/orchestrator"
    [ -f "$orchestrator/go.mod" ] || { echo 'missing admitted orchestrator SDK' >&2; exit 1; }
    if [ -n "${KUASAR_GO_RELEASE_VERSION:-}" ]; then
        python3 -B "$ROOT/release/go_release_consumer.py" fixtures \
            --version "$KUASAR_GO_RELEASE_VERSION" --selection "$KUASAR_GO_RELEASE_SELECTION" \
            --sources "$KUASAR_WORKSPACE_ROOT" --platform "$ROOT" --output "$output" --fixtures "${fixtures[@]}"
    else
        # Keep SDK resolution in the admitted local module closure.
        GOWORK=$(python3 "$ROOT/ci/integration/go_workspace.py" \
            --root "$KUASAR_WORKSPACE_ROOT" --owners orchestrator --source-requirements)
        export GOWORK
        for component in "${fixtures[@]}"; do
            go -C "$orchestrator" build -p "$KUASAR_BUILD_JOBS" -trimpath -o "$output/node-infra-$component" \
                "$ROOT/test/e2e/platform/helpers/$component/main.go"
        done
    fi
fi
