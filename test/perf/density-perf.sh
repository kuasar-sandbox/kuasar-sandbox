#!/usr/bin/env bash
#
# density-perf.sh — sandbox resource-control density harness, human-readable.
#
# Spins up node-ctl + N sandboxes, runs the shared test/perf/workload.py
# inside each guest, and prints a live progress line every 5s plus a
# multi-section report at the end. Output is for humans (terminal + a
# .txt mirror under test/results/); no JSON.
#
# Guest workload (test/perf/workload.py — pulled verbatim into each sandbox):
#
#   MODE=cycles  default. Deterministic grow/rest: each guest grows RSS
#                from WL_RMIN_MIB to WL_RMAX_MIB then releases, WL_CYCLES
#                times across WL_DURATION. Reproducible signal — best for
#                regression tracking. (Default 4 cycles in 30s, 64→192 MiB.)
#   MODE=pareto  Closer to real agent traffic: Poisson(λ=WL_LAMBDA) arrivals
#                with Pareto(α=WL_ALPHA, xmin=WL_XMIN) active durations.
#                Needs longer windows (≥5 min) for stable percentiles.
#   MODE=idle    Boot then sleep — measures the per-sandbox baseline cost
#                (kernel + sandbox-init + idle CH) without workload pressure.
#
# Pages are dirtied with 0xff in 4 MiB chunks so anonymous RSS actually
# faults in on the host UFFD path (otherwise the kernel would defer faults
# and the harness would under-count true memory cost).
#
# Verdict and exit status (after a measured run):
#   PASS (0)      all N admitted and completed
#   DEGRADED (2)  explicit admission refusals or queue cancellations
#   FAIL (1)      OOM, incomplete work, failed process or missing evidence
#
# Knobs (env-driven; only the bracketed group of node-ctl tuning is
# normally left at defaults — set them only when probing the controller).
#
#   Sandbox shape
#     N              concurrent sandboxes (default 8)
#     MEM_MIB        per-sandbox memory zone (default 256)
#     FLOOR_MIB      per-sandbox allocatable floor (default 64)
#     BURST_MIB      per-sandbox startup memory request (default = FLOOR_MIB)
#                    NOTE: yaml field is `resources.startup.memory` (was startup_burst)
#     CAP_MIB        per-sandbox capacity (default = MEM_MIB)
#
#   Workload
#     MODE           cycles | pareto | idle (default cycles)
#     WL_DURATION    workload run seconds inside the guest (default 30)
#     WL_RMIN_MIB    active phase rss min (default 64)
#     WL_RMAX_MIB    active phase rss max (default 192)
#     WL_CYCLES      (cycles) cycles per duration (default 4)
#     WL_LAMBDA      (pareto) Poisson events/s (default 0.5)
#     WL_ALPHA       (pareto) Pareto shape (default 1.5)
#     WL_XMIN        (pareto) Pareto x_min seconds (default 1.0)
#
#   Test windows
#     ADMIT_DEADLINE seconds an admit may sit in the queue before being
#                    canceled; also the host-side observation window when
#                    larger than WL_DURATION. Default = WL_DURATION (current
#                    behavior). Raise for N>>startup_pool/burst so queued
#                    admits get drained before TTL. Drives node-ctl
#                    admission.queue_ttl in the emitted yaml.
#
#   Launch + workspace
#     STAGGER_S      seconds between consecutive sandbox launches (default 0)
#     IMAGE          docker image for guest rootfs (default python:3.12-slim)
#     WORK           workdir for daemon/sandbox logs (default /tmp/density-perf-XXX)
#     PERF_KEEP=1    keep auto-created WORK (explicit WORK is always kept)
#
#   node-ctl controller [advanced]
#     PHYS_MEM, HOST_RES_MEM, PHYS_CPU, HOST_RES_CPU,
#     HIGH_FACTOR, LOW_FACTOR, EMERG_FACTOR, STARTUP_FACTOR,
#     GRANT_PER_SEC_FACTOR,
#     ADM_RATE, ADM_BURST   # admission token bucket; node.md defaults 4/16
#
# Report sink:
#   test/results/density-perf-N{N}.txt (PERF_OUT overrides) — final report
#   verbatim mirror; live PROGRESS lines go to stderr only.
#
# Skips on missing kvm/root/docker/binaries; REQUIRE_KVM=1 turns skip into
# hard failure (CI gate).

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
. "$REPO_ROOT/test/lib/tarstream.sh"
BIN="${BIN:-$REPO_ROOT/bin}"
IMAGE="${IMAGE:-python:3.12-slim}"

skip() {
    echo
    echo "==> density-perf: skipping ($*)"
    if [ "${REQUIRE_KVM:-0}" = "1" ]; then
        echo "REQUIRE_KVM=1 set; failing instead of skipping" >&2
        exit 1
    fi
    exit 0
}

[ -e /dev/kvm ] || skip "/dev/kvm not present"
if [ "$(id -u)" -ne 0 ]; then
    exec sudo -nE bash "$0" "$@"
fi
[ -r /dev/kvm ] && [ -w /dev/kvm ] || skip "/dev/kvm not accessible"

command -v ip >/dev/null 2>&1 || skip "ip not available"
command -v docker   >/dev/null 2>&1 || skip "docker not available"
command -v mkfs.ext4 >/dev/null 2>&1 || skip "mkfs.ext4 not on PATH"
command -v python3  >/dev/null 2>&1 || skip "python3 not on PATH"

for b in sandbox-ctl node-ctl sandbox-init sandbox-runtime.bundle flatten-ctl cloud-hypervisor; do
    [ -e "$BIN/$b" ] || skip "missing $BIN/$b — run 'make build'"
done
VMLINUX="${VMLINUX:-$BIN/vmlinux}"
[ -f "$VMLINUX" ] || skip "no vmlinux at $VMLINUX (run make vmlinux)"

# ---- knobs ----
N="${N:-8}"
MEM_MIB="${MEM_MIB:-256}"
FLOOR_MIB="${FLOOR_MIB:-64}"
BURST_MIB="${BURST_MIB:-$FLOOR_MIB}"
CAP_MIB="${CAP_MIB:-$MEM_MIB}"
MODE="${MODE:-cycles}"
WL_DURATION="${WL_DURATION:-30}"
WL_CYCLES="${WL_CYCLES:-4}"
WL_RMIN_MIB="${WL_RMIN_MIB:-64}"
WL_RMAX_MIB="${WL_RMAX_MIB:-192}"
WL_LAMBDA="${WL_LAMBDA:-0.5}"
WL_ALPHA="${WL_ALPHA:-1.5}"
WL_XMIN="${WL_XMIN:-1.0}"
ADMIT_DEADLINE="${ADMIT_DEADLINE:-$WL_DURATION}"
for value in "$N" "$WL_DURATION" "$ADMIT_DEADLINE"; do
    [[ "$value" =~ ^[1-9][0-9]*$ ]] || { echo "N and durations must be positive integers" >&2; exit 1; }
done
OBSERVE_DURATION=$(( ADMIT_DEADLINE > WL_DURATION ? ADMIT_DEADLINE : WL_DURATION ))

host_total_kib=$(awk '/MemTotal:/ {print $2}' /proc/meminfo)
PHYS_MEM_DEFAULT="$((host_total_kib/1024))MiB"
PHYS_MEM="${PHYS_MEM:-$PHYS_MEM_DEFAULT}"
HOST_RES_MEM="${HOST_RES_MEM:-1GiB}"
PHYS_CPU="${PHYS_CPU:-$(nproc)}"
HOST_RES_CPU="${HOST_RES_CPU:-1}"
HIGH_FACTOR="${HIGH_FACTOR:-0.85}"
STARTUP_FACTOR="${STARTUP_FACTOR:-0.50}"
ADM_RATE="${ADM_RATE:-4}"
ADM_BURST="${ADM_BURST:-16}"
LOW_FACTOR="${LOW_FACTOR:-0.70}"
EMERG_FACTOR="${EMERG_FACTOR:-0.05}"
GRANT_PER_SEC_FACTOR="${GRANT_PER_SEC_FACTOR:-0.20}"
STAGGER_S="${STAGGER_S:-0}"
TICK_S=5

OUT="${PERF_OUT:-$REPO_ROOT/test/results/density-perf-N${N}.txt}"
mkdir -p "$(dirname "$OUT")"
if [ -n "${WORK:-}" ]; then
    PERF_KEEP=1
    mkdir -p "$WORK"
    WORK="$(cd "$WORK" && pwd)"
    # Never reuse another run's logs, database or writable disks.
    existing=$(find "$WORK" -mindepth 1 -maxdepth 1 ! -name blk0.img -print -quit)
    if [ -n "$existing" ]; then
        echo "WORK must be empty except for an optional blk0.img" >&2
        exit 1
    fi
else
    WORK=$(mktemp -d /tmp/density-perf-XXXXXX)
fi
# Keep sockets below the Unix path limit even for long work directories.
RUN_ROOT=$(mktemp -d /run/dp.XXXXXX)
CGROUP=/sys/fs/cgroup/${RUN_ROOT##*/}
CGROUP_CREATED=0
TAPS=()
DAEMON_PID=""
declare -a SB_PIDS=()
declare -a SB_SIDS=()

# Only signal our live jobs. Wait in the parent so a failed sandbox-ctl
# cannot look like a successful workload. Never SIGKILL a sandbox runner.
hangs=0
stop_guests() {
    local i pid status running deadline
    running=$(jobs -pr)
    for pid in "${SB_PIDS[@]}"; do
        if grep -qx "$pid" <<< "$running"; then
            kill -TERM "$pid" 2>/dev/null || true
        fi
    done
    deadline=$((SECONDS + 120))
    for i in "${!SB_PIDS[@]}"; do
        pid=${SB_PIDS[$i]}
        while kill -0 "$pid" 2>/dev/null && (( SECONDS < deadline )); do sleep 1; done
        if kill -0 "$pid" 2>/dev/null; then
            echo "WARN: ${SB_SIDS[$i]} pid=$pid still running, retaining $RUN_ROOT, $CGROUP and $WORK" >&2
            hangs=$((hangs+1))
            status=124
        else
            status=0
            wait "$pid" || status=$?
        fi
        echo "$status" > "$WORK/${SB_SIDS[$i]}.exit"
    done
    SB_PIDS=()
}

cleanup_all() {
    local sid tap
    set +e
    stop_guests
    if [ -n "$DAEMON_PID" ] && grep -qx "$DAEMON_PID" <<< "$(jobs -pr)"; then
        kill -TERM "$DAEMON_PID" 2>/dev/null
        wait "$DAEMON_PID" 2>/dev/null
    fi
    if [ "$hangs" -eq 0 ]; then
        for tap in "${TAPS[@]}"; do ip link delete "$tap" 2>/dev/null; done
        for sid in "${SB_SIDS[@]}"; do rmdir "$CGROUP/$sid" 2>/dev/null; done
        if (( CGROUP_CREATED )); then rmdir "$CGROUP" 2>/dev/null; fi
        rm -rf -- "$RUN_ROOT"
        if [ "${PERF_KEEP:-0}" != 1 ]; then rm -rf -- "$WORK"; fi
    fi
}
trap cleanup_all EXIT
mkdir "$WORK/lib" "$RUN_ROOT/sandboxes"

# ---- workload description (used in both SETUP block and the report) ----
case "$MODE" in
    cycles) WORKLOAD_DESC="'cycles' — each guest grows RSS ${WL_RMIN_MIB}→${WL_RMAX_MIB} MiB then releases, ${WL_CYCLES}× over ${WL_DURATION}s (deterministic)";;
    pareto) WORKLOAD_DESC="'pareto' — Poisson(λ=${WL_LAMBDA}/s) arrivals, Pareto(α=${WL_ALPHA}, xmin=${WL_XMIN}s) active durations, RSS ${WL_RMIN_MIB}-${WL_RMAX_MIB} MiB";;
    idle)   WORKLOAD_DESC="'idle' — boot then sleep ${WL_DURATION}s (per-sandbox baseline cost, no workload)";;
    *)      WORKLOAD_DESC="'$MODE' — see test/perf/workload.py";;
esac

# ---- prepare blk0 ----
BLK0="$WORK/blk0.img"
if ! [ -f "$BLK0" ]; then
    if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
        docker pull "$IMAGE"
    fi
    docker save "$IMAGE" | "$BIN/flatten-ctl" export --output "$BLK0" --no-progress >/dev/null
fi
BLK0_REF="$(plaintext_tarstream_ref "$BLK0")"

mkdir "$CGROUP"
CGROUP_CREATED=1
echo "+memory +cpu" > "$CGROUP/cgroup.subtree_control"
truncate -s 1G "$WORK/diff.template"
mkfs.ext4 -q -F -O ^has_journal "$WORK/diff.template"

WORKLOAD_PY="$(cat "$REPO_ROOT/test/perf/workload.py")"

emit_yaml() {
    local sid="$1" tap="$2"
    {
        cat <<EOF
resources:
  capacity:
    cpu: 1
    memory: ${CAP_MIB}MiB
  allocatable:
    cpu: 1
    memory: ${FLOOR_MIB}MiB
    deflate_on_oom: true
  control:
    cgroup_path: $CGROUP/${sid}
    controller: $RUN_ROOT/sandbox-resource.sock
    sensor:
      psi_some_stall_us: ${PSI_STALL_US:-10000}
      psi_some_window_us: ${PSI_WINDOW_US:-1000000}
      min_interval_ms: ${PSI_MIN_INT_MS:-100}
  startup:
    memory: ${BURST_MIB}MiB
network:
  tap: $tap
boot:
  kernel: file://${VMLINUX}
  runtime: file://${BIN}/sandbox-runtime.bundle
  cmdline: "console=hvc0"
  root:
    base: ${BLK0_REF}
    overlay:
      diff: file://${WORK}/${sid}.diff
      diff_template: file://${WORK}/diff.template
launch:
  exec: /usr/local/bin/python3
  env:
    WL_MODE: "${MODE}"
    WL_DURATION: "${WL_DURATION}"
    WL_CYCLES: "${WL_CYCLES}"
    WL_LAMBDA: "${WL_LAMBDA}"
    WL_ALPHA: "${WL_ALPHA}"
    WL_XMIN: "${WL_XMIN}"
    WL_RMIN_MIB: "${WL_RMIN_MIB}"
    WL_RMAX_MIB: "${WL_RMAX_MIB}"
    PYTHONUNBUFFERED: "1"
  restart: never
  args:
    - "-c"
    - |
EOF
        printf '%s\n' "$WORKLOAD_PY" | sed 's/^/      /'
    } > "$WORK/$sid.yaml"
}

# ---- node-ctl conductor serve config (only the resource_listen controller is live) ----
# install_units=false + api on a throwaway port keep serve from touching host
# systemd / real ports; sandboxes are still launched directly by sandbox-ctl
# against resource_listen.socket.
cat > "$WORK/node-ctl.yaml" <<EOF
api: { domain: density.local, listen: "127.0.0.1:0" }
encryption_key: "0000000000000000000000000000000000000000000000000000000000000000"
proxy: { auth: enforce }
sandbox:
  boot:
    kernel: $VMLINUX
    runtime: $BIN/sandbox-runtime.bundle
paths:
  run_root: $RUN_ROOT
  base_root: $WORK/lib
  config_socket: $RUN_ROOT/node-ctl.socket
  db_path: $WORK/node-ctl.db
units: { dir: $WORK/units, install: false }
resource_listen:
  enabled: true
  socket: $RUN_ROOT/sandbox-resource.sock
  cgroup_scan_paths:
    - $CGROUP
  resources:
    physical_memory: $PHYS_MEM
    physical_cpu: $PHYS_CPU
    host_reserved:
      memory: $HOST_RES_MEM
      cpu: $HOST_RES_CPU
  watermarks:
    operational_margin_factor: 0.10
    high_factor: $HIGH_FACTOR
    low_factor: $LOW_FACTOR
    emergency_factor: $EMERG_FACTOR
    startup_factor: $STARTUP_FACTOR
  rate_limits:
    memory_grant_per_sec_factor: $GRANT_PER_SEC_FACTOR
  admission:
    rate: $ADM_RATE
    burst: $ADM_BURST
    startup_ttl: 30s
    queue_ttl: ${ADMIT_DEADLINE}s
    queue_max_depth: 256
  log_level: info
EOF

# ---- helpers: snapshot host avail / controller counters / cgroup events ----
read_avail() { awk '/MemAvailable:/ {printf "%d", $2/1024}' /proc/meminfo; }

snapshot_counters() {
    python3 "$REPO_ROOT/test/perf/density_results.py" "$WORK" "$N" "$@"
}

snapshot_cgroup() {
    local sid files=()
    for sid in "${SB_SIDS[@]}"; do
        files+=("$CGROUP/$sid/memory.events.local")
    done
    awk '$1=="high" {high+=$2; highs++}
         $1=="oom" {oom+=$2; seen++}
         $1=="oom_kill" {kills+=$2; killed++}
         END {if (seen!=ARGC-1 || killed!=ARGC-1 || highs!=ARGC-1) exit 1; print high+0,oom+0,kills+0}' "${files[@]}"
}

# ---- helper: print the BANNER/SETUP/BOOT sections (only once, into log+tee) ----
say()  { printf '%s\n' "$*"      | tee -a "$OUT"; }
sayf() { printf "$@"             | tee -a "$OUT"; }

: > "$OUT"   # truncate

say "============================================================"
say " density-perf:  N=$N sandboxes,  workload=$MODE,  dur=${WL_DURATION}s"
say "============================================================"
say ""
say " SETUP"
say "   per-sandbox:  zone=${MEM_MIB} MiB  floor=${FLOOR_MIB} MiB  burst=${BURST_MIB} MiB  cap=${CAP_MIB} MiB"
say "   node pool:    ${PHYS_MEM} (host_reserved=${HOST_RES_MEM}, host_cpu=${PHYS_CPU}/${HOST_RES_CPU} reserved)"
say "   watermarks:   high=${HIGH_FACTOR}  low=${LOW_FACTOR}  emergency=${EMERG_FACTOR}"
say "   workload:     $WORKLOAD_DESC"
say "   timing:       workload=${WL_DURATION}s  admit_deadline=${ADMIT_DEADLINE}s  observe=${OBSERVE_DURATION}s  (queue_ttl=${ADMIT_DEADLINE}s)"
say ""

# ---- spin up the resource controller (node-ctl conductor serve, resource_listen) ----
"$BIN/node-ctl" conductor serve --config "$WORK/node-ctl.yaml" >"$WORK/daemon.log" 2>&1 &
DAEMON_PID=$!
for _ in $(seq 1 60); do
    [ -S "$RUN_ROOT/sandbox-resource.sock" ] && break
    kill -0 "$DAEMON_PID" 2>/dev/null || break
    sleep 0.25
done
[ -S "$RUN_ROOT/sandbox-resource.sock" ] || { say " FATAL: node-ctl conductor serve did not bind the resource socket"; cat "$WORK/daemon.log" >&2; exit 1; }

# ---- baseline host memory (taken AFTER daemon up, BEFORE first sandbox) ----
host_baseline_avail=$(read_avail)

# ---- launch sandboxes ----
say " BOOT"
launch_t0=$(date +%s.%N)
for i in $(seq 1 "$N"); do
    sid="sb-perf-$i"
    mkdir "$CGROUP/$sid"
    SB_SIDS+=("$sid")
    tap="${RUN_ROOT##*/}-$i"
    ip tuntap add "$tap" mode tap
    TAPS+=("$tap")
    ip link set "$tap" up
    emit_yaml "$sid" "$tap"
    "$BIN/sandbox-ctl" run \
        --config "$WORK/$sid.yaml" \
        --sandbox-id "$sid" --run-root "$RUN_ROOT/guests" --base-root "$WORK/guests" \
        --ch-binary "$BIN/cloud-hypervisor" \
        >"$WORK/$sid.log" 2>&1 &
    SB_PIDS+=("$!")
    [ "$STAGGER_S" != "0" ] && sleep "$STAGGER_S"
done
launch_t1=$(date +%s.%N)
launch_wall=$(awk -v a="$launch_t0" -v b="$launch_t1" 'BEGIN{printf "%.3f", b-a}')

# Give the daemon a moment to log admit events for the just-launched sandboxes.
sleep 1
boot=$(snapshot_counters)
read -r boot_admits _ _ boot_rejects _ <<< "$boot"
sayf "   launched %d sandboxes in %.2fs (stagger=%ss)\n" "$N" "$launch_wall" "$STAGGER_S"
sayf "   admitted by node-ctl: %d of %d  (rejected: %d)\n" \
    "$boot_admits" "$N" "$boot_rejects"
say ""

# ---- monitor loop (each tick prints to stderr only — keeps OUT clean) ----
echo " PROGRESS (host MemAvailable and cumulative events)" >&2
row_fmt="  %6s %9s %7s %7s %6s %6s %6s %6s %6s %6s %6s\n"
printf "$row_fmt" time avail_MiB adm/N done set grants rej cnl high oom kills >&2
min_avail=$host_baseline_avail
elapsed=0
# A guest admitted just before the TTL still needs its full workload
# interval. Bound that drain and allow a short grace for boot and shutdown.
limit=$((ADMIT_DEADLINE + WL_DURATION + 5))
while (( elapsed < limit )); do
    tick=$TICK_S
    if (( elapsed < OBSERVE_DURATION && elapsed + tick > OBSERVE_DURATION )); then
        tick=$((OBSERVE_DURATION - elapsed))
    elif (( elapsed + tick > limit )); then
        tick=$((limit - elapsed))
    fi
    sleep "$tick"
    elapsed=$((elapsed + tick))
    avail=$(read_avail)
    if (( avail < min_avail )); then min_avail=$avail; fi
    counts=$(snapshot_counters)
    read -r adm grants settled rejects canceled completed _ <<< "$counts"
    pressure=$(snapshot_cgroup)
    read -r high oom kills <<< "$pressure"
    printf "$row_fmt" "${elapsed}s" "$avail" "$adm/$N" "$completed" "$settled" "$grants" \
        "$rejects" "$canceled" "$high" "$oom" "$kills" >&2
    # A pipeline here would itself be an active job.
    if (( elapsed >= OBSERVE_DURATION )) && [ "$(jobs -pr)" = "$DAEMON_PID" ]; then break; fi
done

stop_guests
counts=$(snapshot_counters --final)
read -r final_admits final_grants final_settled final_rejects final_canceled completed failed <<< "$counts"
pressure=$(snapshot_cgroup)
read -r final_high final_oom final_kills <<< "$pressure"
final_avail=$(read_avail)
peak_drop=$((host_baseline_avail - min_avail))
post_drop=$((host_baseline_avail - final_avail))
peak_per_sb=$(awk -v d="$peak_drop" -v n="$N" 'BEGIN{printf "%.1f", d/n}')
post_per_sb=$(awk -v d="$post_drop" -v n="$N" 'BEGIN{printf "%.1f", d/n}')
projected=$(awk -v a="$min_avail" -v p="$peak_per_sb" 'BEGIN{
    if (p > 0.5) printf "%d", a/p; else print "n/a (per-sandbox cost too small to project)"
}')

if ! grep -qx "$DAEMON_PID" <<< "$(jobs -pr)"; then
    verdict=FAIL
    verdict_reason="resource controller exited early"
elif (( final_oom || final_kills || hangs || failed )); then
    verdict=FAIL
    verdict_reason="$failed failed or incomplete, $hangs hangs, $final_oom cgroup OOM events, $final_kills kills"
elif (( final_rejects || final_canceled )); then
    verdict=DEGRADED
    verdict_reason="$final_rejects rejection(s), $final_canceled queue cancellation(s)"
elif (( final_admits != N || completed != N )); then
    verdict=FAIL
    verdict_reason="inconsistent admission or completion counts"
else
    verdict=PASS
    verdict_reason="all $N admitted and completed, no cgroup OOMs"
fi

# ---- RESULT section ----
say ""
say " RESULT       verdict: $verdict"
say "              ($verdict_reason)"
say ""
say "   density"
sayf "     MemAvailable: baseline=%d MiB, min=%d MiB, end=%d MiB\n" "$host_baseline_avail" "$min_avail" "$final_avail"
if [ "$verdict" = PASS ]; then
    sayf "     peak per-sandbox cost:           ~%s MiB MemAvailable\n" "$peak_per_sb"
    sayf "     after-release per-sandbox:       ~%s MiB MemAvailable\n" "$post_per_sb"
    sayf "     projected ceiling (peak basis):  ~%s sandboxes\n" "$projected"
fi
say ""
say "   admission"
sayf "     %d admitted / %d rejected / %d queue-canceled / %d completed / %d failed or incomplete\n" \
    "$final_admits" "$final_rejects" "$final_canceled" "$completed" "$failed"
sayf "     %d settled / %d burst grants / %d sandbox-ctl hang(s)\n" "$final_settled" "$final_grants" "$hangs"
say "     queue depth and controller reclaims: unavailable"
say ""
say "   pressure"
sayf "     cgroup memory.high events: %d across %d sandboxes\n" "$final_high" "$N"
sayf "     cgroup OOM events: %d / OOM kills: %d\n" "$final_oom" "$final_kills"
say ""
say "   notes"
say "     host 'used' is NOT reported — page cache movement makes it noisy and"
say "     not attributable to sandboxes. MemAvailable is the right density metric."
say ""
if [ "${PERF_KEEP:-0}" = 1 ] || (( hangs )); then
    say " ARTIFACTS    $WORK/"
    say "   daemon.log  sb-perf-{1..$N}.{log,exit}"
fi
say ""
say "============================================================"
echo "  full report: $OUT" >&2
case "$verdict" in
    PASS) exit 0 ;;
    DEGRADED) exit 2 ;;
    *) exit 1 ;;
esac
