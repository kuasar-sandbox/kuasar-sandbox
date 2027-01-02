# Agent workload examples

## Docker: what survives a pause?

[Compare disk-only and memory recovery](docker-pause/README.md) with a file and a running process on ARM64 KVM. This v0.4.0 trial needs only the node-infra Docker image and Python on a prepared host.

## Workbench: agent frameworks and tools

These independently runnable examples target Kuasar Sandbox **v0.4.0 Stable** with an isolated native Linux x86_64 KVM Workbench and pinned dependencies. They are not claims about other SDK versions, production deployment, or real model inference.

- [OpenCode: reconnect to a retained server](opencode/README.md). Verify the same stock server process, session and Guest identity after Pause/Resume through the authenticated HTTP API.
- [Deep Agents: call a framework tool after reconnect](deep-agents/README.md). Verify byte-exact files, the same sandbox and guest boot identity, and the result of an actual Deep Agents execute tool.
- [LangGraph: pause a workflow at human approval](langgraph-approval/README.md). Verify a separate application client process can resume a persisted graph checkpoint and the same guest worker's process-memory nonce, PID and files. Approval and rejection paths both clean up their sandbox.

Use a fresh task-owned Workbench per example. The [release-matched Demo guide](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/release-v0.4.0/test/demo/DEMO.md) supplies the template and SDK endpoint; the first-command Docker trial does not expose this service.
