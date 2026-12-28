# Deep Agents on Kuasar Sandbox v0.4.0

Run the actual Deep Agents `execute` tool through the existing E2B adapter into a self-hosted MicroVM. This example uses a deterministic scripted model, not an LLM service or an E2B cloud account. It validates upload, guest execution, byte-exact download, pause and reconnect to the same sandbox and Guest boot ID, retained files, a real framework tool invocation, and deletion (HTTP 404).

## Scope and prerequisites

- [Kuasar Sandbox v0.4.0 Stable](https://github.com/kuasar-sandbox/kuasar-sandbox/releases/tag/release-v0.4.0), native Linux x86_64 KVM, matching release Workbench, CPython 3.12.3.
- `deepagents==0.6.12`, `langchain-e2b==0.0.5`, `e2b==2.25.1`. The supplied 71-package hash lock is specific to the verified Linux x86_64 CPython 3.12 wheel set. Do not substitute the latest adapter: 0.0.7 requires E2B >=2.32.0, outside this tested configuration. This does not demonstrate a Kuasar incompatibility with newer SDKs.
- A fresh, task-owned official Workbench E2B Demo with the snapshot template built and control/data TLS listeners ready. This witness deliberately refuses all endpoints outside the local demo fixture. It must not be run against an existing production endpoint.
- No real LLM, API model key, custom adapter, production credentials or changes to the Kuasar/SDK packages are required.

## Reproduce

1. On a native Linux x86_64 KVM host, follow the **v0.4.0** [release Workbench demo](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/release-v0.4.0/test/demo/DEMO.md#1-releaseworkbench-workflow-recommended). Before running the linked installation blocks, set `export RELEASE_VERSION=release-v0.4.0 DOWNLOAD_WORKBENCH=1` in the same host Bash shell. Do not select the latest Stable implicitly. Keep `WB`, `STATE`, and `NAME` from the guide in the host terminal. Use a new Workbench (4 CPUs / 12 GiB, bridge networking).
The examples live in the main repository; the runtime and Workbench inputs must come from the pinned release. Initial artifact and wheel downloads need Internet access, and even the Quick Demo checks real Guest egress. Offline wheel installation does not make the entire procedure offline.

2. From this example's directory, on Linux x86_64 with CPython 3.12.3, download the pinned wheels (only public package downloads), then copy the example and wheelhouse to that same instance. Do not copy credentials or use a shared working directory.

```bash
python3.12 -m pip download --require-hashes --only-binary=:all: \
  --dest wheelhouse -r requirements.hashes
wb() { python3 "$WB" --root "$STATE" --name "$NAME" "$@"; }
wb exec -- mkdir -m 700 /work/launch-smoke
tar -cf - requirements.hashes framework_check.py stable_adapter_smoke.py wheelhouse |
  wb exec -- tar -xf - -C /work/launch-smoke
wb exec -- python3 -m venv /work/launch-smoke/venv
wb exec -- /work/launch-smoke/venv/bin/python -m pip --isolated install \
  --require-hashes --only-binary=:all: --no-index \
  --find-links /work/launch-smoke/wheelhouse \
  -r /work/launch-smoke/requirements.hashes
wb exec -- /work/launch-smoke/venv/bin/python -m pip check
```

3. Run the prepared official Demo in one host terminal with `--quick --pause`. Continue interactive stages up to **snapshot template built**; leave the Demo paused at this prompt before creating its own Guest.

```bash
wb exec -- python3 -B /work/prepared/test/demo/prepared.py run \
  --workdir /work/prepared --data-dir /work/kuasar-demo-deepagents --quick --pause
```

4. In a second host terminal, restore the identical Workbench variables and enter the same instance with `python3 "$WB" --root "$STATE" --name "$NAME" exec`. Run the next block inside that shell. The Demo writes a private `cli.env` in its own run directory. The following commands require exactly one run in the newly created demo data directory and read the template from that same run. Never print or publish the private environment file.

```bash
set -eu
set -- /work/kuasar-demo-deepagents/runs/*/cli.env
if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
  echo "Expected exactly one task-owned Demo handoff" >&2
  exit 1
fi
HANDOFF="$1"
. "$HANDOFF"
export E2B_API_URL="https://api.$E2B_DOMAIN"
export TEMPLATE_ID="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["status"]=="ready" and d["kind"]=="snp"; print(d["templateID"])' "${HANDOFF%/*}/build-status.json")"
/work/launch-smoke/venv/bin/python -B /work/launch-smoke/stable_adapter_smoke.py
```

5. A successful witness ends with `STABLE ADAPTER AND FRAMEWORK WITNESS PASS`. It deletes only the sandbox it creates. Return to the first terminal and finish the packaged quick Demo; follow the official guide to stop preparation and the exact owned Workbench, using the same data directory. Resolve cleanup errors before reusing resources. Never publish private diagnostic logs.

## Verified result and limitations

On Dec 26, 2026, these exact witness and framework source files ran successfully in a native x86_64 KVM Workbench with Kuasar Sandbox v0.4.0 Stable and all 71 pinned wheels installed strictly offline from a verified wheelhouse. The original run also completed the packaged quick Demo and removed the task-owned Workbench. Observed: same sandbox ID and Guest boot ID, exact retained input/result bytes, a second command, actual Deep Agents graph routing its built-in tool through the adapter, and exact sandbox deletion HTTP 404. The manual reproduction steps above are an adaptation of that tested automated handoff; they have not been independently rerun verbatim.

This is a narrowly scoped synchronous Python integration witness, not a benchmark, a real-model inference result, a production qualification, a CLI integration or validation of newer SDK releases. For the original technical note, see [Kuasar Sandbox #637](https://github.com/orgs/kuasar-sandbox/discussions/637) and [Deep Agents #8900](https://github.com/langchain-ai/deepagents/discussions/8900).

For deployment responsibilities and private vulnerability reporting, see the exact-release [trust boundaries](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/release-v0.4.0/docs/security.md) and [Security Policy](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/release-v0.4.0/SECURITY.md). These examples are not an independent security audit.
