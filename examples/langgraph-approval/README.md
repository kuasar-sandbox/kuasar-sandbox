# Pause a stateful LangGraph workflow on Kuasar Sandbox v0.4.0

A workflow can wait for human approval without keeping its application client process running. LangGraph persists the workflow checkpoint in SQLite; Kuasar Sandbox pauses the MicroVM and preserves the running guest job, including its memory and files. This example demonstrates both kinds of state with a synthetic sales-report job, without an LLM or external model service.

## Verified result (December 28, 2026)

On the published **Kuasar Sandbox v0.4.0 Stable** release, in an isolated native Linux x86_64 KVM Workbench, using CPython 3.12.3 and 56 hash-verified local wheels:

- Process A created a sandbox from the official Demo's snapshot template. A guest Python worker prepared four rows totaling $400, with a process-memory-only random nonce and a persistent marker file. The client paused the sandbox, confirmed its exact ID was in the paused state, committed the graph state, reached a side-effect-free approval interrupt, and exited.
- Process B reopened the same SQLite graph thread and reconnected to the original sandbox. The worker PID, in-memory nonce, marker, and partial totals matched (the guest boot ID was not captured in this particular test); the remaining four rows completed the $740 report (East $400, West $340). Cleanup verified authenticated GET HTTP 404 for the exact sandbox.
- A separate sandbox and graph thread followed the rejection branch. The finish node was not invoked; deletion was verified with exact-ID HTTP 404.
- The packaged official Quick Demo also completed and the task-owned Workbench and services were removed.

Both cases passed using the exact Python source and dependency lock supplied here. The Workbench test used separate client invocations. This is a bounded, synchronous standalone workflow test, not production qualification, a latency benchmark, proof of a coordinator crash during side effects, proof of cross-host migration, or newer E2B SDK compatibility.

## Prerequisites

- [Kuasar Sandbox v0.4.0 Stable](https://github.com/kuasar-sandbox/kuasar-sandbox/releases/tag/release-v0.4.0), native Linux x86_64 KVM, matching release Workbench.
- Python 3.12 and a new, isolated task-owned Workbench E2B Demo with its snapshot template, trusted TLS, and control/data listeners ready. The witness refuses non-demo endpoints; never run it against a production service. The first-command Docker trial is not an external SDK service.
- Direct dependencies: `langgraph==1.3.6`, `langgraph-checkpoint==4.4.2`, `langgraph-checkpoint-sqlite==3.2.0`, `e2b==2.25.1`. The transitive hash lock is supplied. No LangSmith or LLM credentials are needed.

## Reproduce the isolated Workbench test

Follow the [v0.4.0 release Workbench demo procedure](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/release-v0.4.0/test/demo/DEMO.md#1-releaseworkbench-workflow-recommended) to acquire and prepare exact v0.4.0 artifacts and start a fresh Workbench. Before running the linked installation blocks, set `export RELEASE_VERSION=release-v0.4.0 DOWNLOAD_WORKBENCH=1` in the same host Bash shell. Do not select the latest Stable implicitly. The verified run used 4 CPUs, 12 GiB RAM and bridge networking. Keep the variables `WB`, `STATE`, and `NAME` referring to this dedicated instance.

The examples live in the main repository; the runtime and Workbench inputs must come from the pinned release. Initial artifact and wheel downloads need Internet access, and even the Quick Demo checks real Guest egress. Offline wheel installation does not make the entire procedure offline.

1. Download the pinned dependencies on Linux x86_64 with Python 3.12, then transfer only these source files and wheelhouse into the new Workbench:

```sh
python3.12 -m pip download --require-hashes --only-binary=:all: \
  --dest wheelhouse -r requirements.lock
wb() { python3 "$WB" --root "$STATE" --name "$NAME" "$@"; }
wb exec -- mkdir -m 700 /work/approval-smoke
tar -cf - requirements.lock workflow.py guest_job.py wheelhouse |
  wb exec -- tar -xf - -C /work/approval-smoke
wb exec -- python3 -m venv /work/approval-smoke/venv
wb exec -- /work/approval-smoke/venv/bin/python -m pip --isolated install \
  --require-hashes --only-binary=:all: --no-index \
  --find-links /work/approval-smoke/wheelhouse -r /work/approval-smoke/requirements.lock
wb exec -- /work/approval-smoke/venv/bin/python -m pip check
```

2. In one host terminal, run the prepared official Demo with `--quick --pause`. Continue to the prompt after "snapshot template built" and leave the Demo paused before its own Guest launch.

```sh
wb exec -- python3 -B /work/prepared/test/demo/prepared.py run \
  --workdir /work/prepared --data-dir /work/kuasar-demo-langgraph --quick --pause
```

3. In a second host terminal, restore the same Workbench variables and enter that instance with `python3 "$WB" --root "$STATE" --name "$NAME" exec`. Run the next block inside that shell. Use the task-owned Demo's handoff and snapshot template. Do not print the private environment file or copy it outside the instance.

```sh
set -eu
umask 077
set -- /work/kuasar-demo-langgraph/runs/*/cli.env
[ "$#" -eq 1 ] && [ -f "$1" ]
HANDOFF="$1"
. "$HANDOFF"
export E2B_API_URL="https://api.$E2B_DOMAIN"
export TEMPLATE_ID="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["status"]=="ready" and d["kind"]=="snp"; print(d["templateID"])' "${HANDOFF%/*}/build-status.json")"
cd /work/approval-smoke
venv/bin/python -B workflow.py --backend workbench start /tmp/approval-yes
# The first client has exited. The MicroVM is paused.
venv/bin/python -B workflow.py --backend workbench approve /tmp/approval-yes
venv/bin/python -B workflow.py --backend workbench start /tmp/approval-no
venv/bin/python -B workflow.py --backend workbench reject /tmp/approval-no
```

Expect a PAUSED AT APPROVAL message from each start, APPROVAL FINISHED and REJECTION FINISHED from the separate processes. A successful completion includes the exact-ID deletion check in code.

4. Return to the official Demo terminal and finish the quick Demo. Use its documented stop and cleanup commands for the exact owned instance; resolve cleanup errors before reusing resources.

These manual instructions adapt the verified automated Workbench handoff. They have not been independently rerun verbatim. The executable statements and lock have not been changed; only stale pre-validation source descriptions have been updated.

## Local graph control (no MicroVM)

If you only want to exercise LangGraph's SQLite checkpoint and interrupt, the same source supports a local file-mailbox worker. It does not pause a MicroVM and is not product evidence.

```sh
uv venv --python 3.12 .venv
uv pip sync --python .venv/bin/python --require-hashes --only-binary=:all: requirements.lock
P=$(mktemp -d /tmp/kuasar-approval-XXXXXX)
.venv/bin/python workflow.py start "$P/yes"
.venv/bin/python workflow.py approve "$P/yes"
.venv/bin/python workflow.py start "$P/no"
.venv/bin/python workflow.py reject "$P/no"
```

## Boundaries

The approval node is intentionally free of external side effects, because LangGraph re-enters the interrupted node on resume. This example is not an exactly-once job scheduler. A create-intent guard prevents blindly replaying an uncertain create. On unexpected failure inspect the dedicated fixture; if its ID was recorded, use `workflow.py --backend workbench cleanup DIRECTORY`. Never infer that a timed-out create did not happen. SQLite contains the thread and sandbox identity/receipt, not API credentials. Keep it private and supply trusted demo credentials separately. The approval wait is scoped to the lifetime of the task-owned sandbox; there is no assertion that a production retention policy holds indefinitely.

Further reading: [LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts), [persistence](https://docs.langchain.com/oss/python/langgraph/persistence), and the [Kuasar SDK lifecycle guide](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/release-v0.4.0/docs/sandboxes.md).

For deployment responsibilities and private vulnerability reporting, see the exact-release [trust boundaries](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/release-v0.4.0/docs/security.md) and [Security Policy](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/release-v0.4.0/SECURITY.md). These examples are not an independent security audit.
