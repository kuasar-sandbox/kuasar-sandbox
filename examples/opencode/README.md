# Retain an OpenCode server on Kuasar Sandbox v0.4.0

Pause a self-hosted MicroVM while an OpenCode client is disconnected, then reconnect to the retained server and session. This example uses the stock OpenCode v2.7.0 server and its documented HTTP API, not an adapter or a model provider. It verifies the same sandbox ID, Guest boot ID, server PID and process start time, session ID, and a workspace marker after Pause/Resume.

## Prerequisites

- [Kuasar Sandbox v0.4.0 Stable](https://github.com/kuasar-sandbox/kuasar-sandbox/releases/tag/release-v0.4.0), native Linux x86_64 KVM, matching release Workbench and its E2B Demo.
- Stock [OpenCode v2.7.0 Linux x64](https://github.com/anomalyco/opencode/releases/tag/v2.7.0) and the release-provided Python environment with `e2b==2.25.1`.
- A new, task-owned standalone Workbench. The witness refuses non-Demo endpoints. The Demo's trusted TLS and scoped forwarding token are retained, as is OpenCode's password authentication. Do not expose this test server publicly or use production credentials.

No model API key or vendor E2B plugin is needed; the example creates and reads an idle session without inference.

## Reproduce

1. Follow the [v0.4.0 release Workbench procedure](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/release-v0.4.0/test/demo/DEMO.md#1-releaseworkbench-workflow-recommended) to acquire and prepare the pinned release in a fresh Workbench. Set `export RELEASE_VERSION=release-v0.4.0 DOWNLOAD_WORKBENCH=1` before the installation blocks in your host shell. Keep `WB`, `STATE` and `NAME` from that guide (the tested Workbench used 4 CPUs, 12 GiB and bridge networking).

2. From this example directory in the main repository, download the official archive on the host and verify its digest. The witness uploads the checked archive via the SDK; Guest Internet access is not needed for the OpenCode download. The packaged Quick Demo still checks Guest egress, and acquiring the host-side artifacts needs Internet access.

```bash
curl -fL https://github.com/anomalyco/opencode/releases/download/v2.7.0/opencode-linux-x64.tar.gz \
  -o opencode.tar.gz
echo 'da3079ad0a80fa2c4c751ac5a14e1d6f7877f2529cbc417a039fe563e7171c60  opencode.tar.gz' | sha256sum -c

wb() { python3 "$WB" --root "$STATE" --name "$NAME" "$@"; }
wb exec -- mkdir -m 700 /work/launch-smoke
tar -cf - opencode_smoke.py fixture_dns.py opencode.tar.gz |
  wb exec -- tar -xf - -C /work/launch-smoke
```

3. Run the prepared Demo in one host terminal using its interactive quick mode. Continue up to the prompt following **snapshot template built**, then leave it paused before the Demo creates its own Guest.

```bash
wb exec -- python3 -B /work/prepared/test/demo/prepared.py run \
  --workdir /work/prepared --data-dir /work/kuasar-demo-opencode --quick --pause
```

4. In a second terminal, restore the same Workbench variables and enter that instance with `python3 "$WB" --root "$STATE" --name "$NAME" exec`. Run the next block inside that shell. The Demo's handoff contains private credentials; do not print or share it.

```bash
set -eu
umask 077
set -- /work/kuasar-demo-opencode/runs/*/cli.env
[ "$#" -eq 1 ] && [ -f "$1" ]
HANDOFF="$1"
. "$HANDOFF"
export E2B_API_URL="https://api.$E2B_DOMAIN"
export TEMPLATE_ID="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["status"]=="ready" and d["kind"]=="snp"; print(d["templateID"])' "${HANDOFF%/*}/build-status.json")"
python3 -B /work/prepared/test/demo/prepared.py python \
  --workdir /work/prepared --output /work/launch-smoke/python
/work/launch-smoke/python -B /work/launch-smoke/fixture_dns.py
```

The fixture resolver is limited to the local Demo forwarding names. It neither changes the SDK nor disables TLS checks. A successful run prints `OPENCODE SERVER WITNESS PASS` and confirms HTTP 404 for the exact sandbox it created. Return to the first terminal, finish the packaged Quick Demo, and stop and clean up the owned Workbench using its documented commands and the same data directory. If creation or cleanup is uncertain, inspect only the task-owned fixture before retrying.

## What this establishes

On December 30, 2026, the witness passed against the published v0.4.0 Stable release in a native x86_64 KVM Workbench. The stock server accepted authenticated HTTPS API requests, created a session in a synthetic workspace, and preserved its original process and session identity across a confirmed memory Pause/Resume. The client used a new HTTPS connection and the current scoped forwarding token. It verified the workspace marker and deletion, and the packaged Quick Demo completed with the owned Workbench removed.

The manual steps above adapt the verified automated handoff. They have not been independently rerun verbatim. This is a standalone server and idle-session retention witness, not a native OpenCode TUI reconnection test, a vendor E2B plugin integration, a real-model run, recovery of in-flight inference, cross-host migration, or production qualification.

See the [OpenCode server documentation](https://opencode.ai/docs/cli/web), [version-pinned session handlers](https://github.com/anomalyco/opencode/blob/v2.7.0/packages/server/src/handlers/session.ts) and [Kuasar lifecycle and application-port guide](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/release-v0.4.0/docs/sandboxes.md).
