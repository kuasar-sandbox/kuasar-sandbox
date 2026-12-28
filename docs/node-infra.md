[English](node-infra.md) | [简体中文](node-infra_zh.md)

# Deploy and operate a node-infra system container

This guide deploys one kuasar-sandbox data-plane node from the **node-infra**
image. The matching deployment archive supplies host service tools and examples.
This guide owns the host/container binding,
installation and instance lifecycle. Component repositories remain authoritative
for their native configurations and APIs. Platform node-pool routing, host
device allocation and external Cache/Store service deployment have their own
owners.

## Choose an entry point

| Task | Entry | Additional inputs |
| --- | --- | --- |
| Run the first Guest command | Docker commands below | Dedicated empty volume; the profile initializes native inputs. |
| Run with your own site configuration | [Direct Docker development](#direct-docker-development) | Native configuration, credentials, durable paths and resource budgets. |
| Manage a host service with stop/recovery hooks | [Install and operate](#install-and-operate) | Matching deployment archive and rootful Podman/Quadlet. |
| Operate a Worker Pod | [Kubernetes Worker contract](#kubernetes-worker-contract) | Pilot operator and a compatible node-infra image. |

## Kubernetes Worker contract

Use [Piloter](https://github.com/kuasar-sandbox/piloter) for an optional,
**candidate-only** deployment on trusted Linux amd64 nodes. Each Worker has
its own API, Proxy, templates and data. Keep its address with its sandbox IDs.
Two replicas can share a Kubernetes node. They do not migrate a live sandbox.
The initial test scope is K3s 1.34.3, containerd 2.1.5, IPv4 and dedicated
local filesystem volumes. Validate other CSI drivers and network paths
separately. The regular v0.4.0 release predates the required maintenance API.

### Prepare one matched candidate

From a trusted Linux amd64 source workspace, use the native
`node-infra-x86_64.json` build record and the OCI archive next to it.
`make node-infra-image TARGET_ARCH=x86_64` produces both from the six
source repositories. Select a reviewed, clean Piloter checkout with the
matching CRI protocol, installer, import and recovery tools. The command
below builds that checkout with Go 1.25+, Make, Git and Python 3.11+.
Set `RECEIPT`, `PILOT_SHA` (full commit), `PILOT_VERSION` and
`CA_BUNDLE` (public PEM roots) before running it in the platform repository.

```sh
python3 -B release/kubernetes.py --receipt "$RECEIPT" --piloter ../piloter \
  --revision "$PILOT_SHA" --version "$PILOT_VERSION" --ca "$CA_BUNDLE" --output candidate
(cd candidate && sha256sum -c SHA256SUMS && tar xzf piloter-linux-amd64.tar.gz)
```

The tool copies the original node-infra bytes, checks the embedded component
record and CRI hooks, then records both image digests in `compatibility.json`.
Keep the exact checksums with the acceptance results. No release is published.
For a first installation follow the extracted `piloter/README.md` and
`piloter/docs/quickstart.md`. Import both archives on each eligible node.
For an upgrade back up the site files, keys, bindings and volumes. Explicitly
select the matched Worker digest and helper image in a maintenance window.
Review each WorkerSet's effective revision. An ACL reload changes the revision
while preserving the Pod. An ordinary same-image drain can be automatic
(default) or manual and preserves the data. A Worker image digest change
requires manual drain, seal and retirement per ordinal. Prepare a fresh
volume, binding, key and bootstrap inputs for every new generation, including
rollback to a previous digest after startup was authorized. Confirm bootstrap
and readiness before moving on. Check both running images after rollout.
Retain the previous pair, site files and credentials for rollback. Never remove
volume identity markers to force recovery. See the extracted `piloter/docs/recovery.md`.

### Qualify the candidate on two disposable nodes

Platform source CI runs the offline packaging and preflight tests through
`make test-release-tools`. A trusted lab job must run the following separate
test on the actual candidate. **This test interrupts egress, deletes an
operator Pod and takes the secondary node offline.** Keep the cluster's
control plane, the job and the HTTP 200 probe outside the secondary node.
Use a dedicated kubeconfig and a lab-specific executable `POWER_HOOK` that
accepts `stop NODE` and `start NODE`, targets only the named secondary and
can safely retry start. Keep an independent way to restore the node.

Install both replicas and `pilot-site` from the paired package, without any
Workers. Set `LAB_CONTEXT`, `PRIMARY`, `SECONDARY`, `STORAGE_CLASS`,
`PROBE_URL` (`http://IPv4:port/path`) and a fresh `RESULTS` directory.
Use a WaitForFirstConsumer StorageClass. Reserve one Worker on the primary
and two on the secondary, each with 4 CPUs, 9 GiB memory and a 32 GiB claim.
Allow space for four claims overall, or eight with the image rollback test,
in addition to any retained volumes from earlier runs.
Install `e2b==2.25.1` and place the quick start's private seed under
`$INPUTS/seed`. Use a guest with root, Bash, head and timeout.

```sh
python3 -B test/kubernetes/acceptance.py --context "$LAB_CONTEXT" \
  --artifacts "$INPUTS" --piloter candidate/piloter --namespace research \
  --primary "$PRIMARY" --secondary "$SECONDARY" --storage-class "$STORAGE_CLASS" \
  --probe-url "$PROBE_URL" --node-hook "$POWER_HOOK" --output "$RESULTS" --retire-test-data
```

The suite checks the installed digests, SDK operations, actual traffic,
interrupted policy recovery, leader transfer, ordered replacement and node
recovery. It changes and reverts a Pod annotation using automatic and manual
drain. An unsatisfied readiness gate then keeps a replacement out of service
after startup authorization. The suite rolls back that Worker, checks the
original data binding and confirms that the peer continued serving.
For a real image rollback, pre-import and approve a compatible previous
digest in the installer, then add `--previous-image REPOSITORY@sha256:DIGEST`.
The suite imports the test Bundle and probes the new Pod before confirming
bootstrap in both directions. Returning to the first digest uses a third
data generation.

`--retire-test-data` authorizes scripted, operation-specific approvals **only
for disposable data created by this run**. The suite checks that deleting
a nonempty set is denied, scales down and back up with a new Worker and fresh
storage, then retires the Workers in descending order and deletes the empty
sets. It verifies that every PVC remains bound to its original PV. Retained
data requires separate cleanup authorization. Require exit code zero and a
final `retired` event in `events.jsonl`. After an interruption inspect the
events and resolve blocked operations before retrying. Never upload the private seed.

### Runtime and storage

Pilot runs one privileged system container per Worker Pod. Use a build that
includes the CRI entry point and Conductor maintenance API. Pilot sets
`NODE_INFRA_CRI=1`, supplies the normal site files, installs
`/opt/pilot/pilot-ctl` and projects its identity, service-account token,
private management credentials and `/opt/pilot/net/areas.json`. The image
starts `/sbin/init` as PID 1. This mode requires separate PID, network and
mount namespaces, writable root, private tmpfs at `/run`, delegated cgroup v2
with CPU and memory limits, KVM, TUN and BPF support. Only run this privileged
workload on trusted nodes with an admission policy protecting the Pod spec
and its inputs. The operator owns replacement with `restartPolicy: Never`.

Before starting the switch or Conductor, `node-infra-cri.service` locks the
root directory of the dedicated PVC mounted at `/var/lib/node-infra`. The
helper verifies startup authorization and records WorkerSet UID, ordinal and
Pod UID in `.pilot-identity` using an atomic replacement and fsync. A busy
lock, an unrecognized nonempty volume, an identity mismatch or an attempt to
reuse the recorded Pod UID blocks startup. The system manager retains the
lock through network cleanup. Storage must support directory flock and fsync.
Independently fence a lost node before recovery. The lock alone cannot prove
that the old VM or its storage client is gone.

With Areas enabled, the image identifies the CNI uplink by the Pod IPv4
address and uses the native shared Pool path. The local pair and a private
owner namespace live only for this Pod. The primary namespace retains the
CNI device and its default route. Reserve `198.18.0.1` for the local Geneve
endpoint. Use Connector-compatible CNIs and verify the actual traffic path
and teardown after a hard stop. Pilot requests policy changes through
`pilot-ctl manage`. The CRI helper serializes reloads and checks the current
Gateway PID, generation and native health. A failed policy update stops
ordinary egress. Adding or removing the entire egress path requires Pod
replacement. Inspect `journalctl -u node-infra-cri -u node-infra-network
-u connector-egress -u node-infra-manage` and the native
`/usr/libexec/node-infra/node-infra-runtime health` probe before recovery.

A CRI startup checks the node-ctl maintenance protocol before authorizing
a writer. A failed CRI or network preparation asks container PID 1 to exit
with status 78. Inspect the previous logs and correct the configuration.
Always wait for Pilot to confirm execution termination and volume release.

The system manager owns each transaction in `node-infra-cri-reload.service`.
An interrupted client can retry. The gateway must advance its configuration
generation or start from a confirmed stop. A matching file alone cannot
acknowledge the request. A timeout or failed transaction stops egress.
Check the unit journal and compare `/run/node-infra/cri-areas.applied`
with the SHA-256 of the projected `/opt/pilot/net/areas.json`. These files
belong to the running Pod. Never transplant them to another instance.

## Run your first Guest with Docker

Use a native Linux host meeting the [host requirements](#prerequisites-and-release-inputs).
Choose a published aggregate from [Releases](https://github.com/kuasar-sandbox/kuasar-sandbox/releases)
and replace `<aggregate-tag>` below, preserving `release-`. Use an unused container
name and an empty dedicated volume. The image supplies the node services and
Guest boot inputs; `quickstart` initializes private credentials and a shell workload.
For offline use, load that release's Docker archive and set `IMAGE` to its loaded
image ID instead of running the first three commands.

```sh
RELEASE_VERSION='<aggregate-tag>'
IMAGE="ghcr.io/kuasar-sandbox/node-infra:$RELEASE_VERSION"
docker pull "$IMAGE"
docker run -d --tty --name ks-dev --pull=never --privileged \
  --cgroupns=private --cpus=4 --memory=6g --memory-swap=6g \
  --tmpfs /run --tmpfs /run/lock --tmpfs /tmp:exec --stop-timeout=420 \
  --network=bridge -v ks-dev-data:/var/lib/node-infra "$IMAGE" quickstart
docker exec ks-dev node-infra-run -- /bin/sh -c 'printf "hello from guest\n"'
```

`node-infra-run` waits for initialization and an idle runner, executes the supplied argument vector in a fresh MicroVM, returns its output and exit code, and deletes that Guest. It uses the Conductor and Proxy inside the node. The example publishes no host ports and needs no Guest internet access. The 4 CPU and 6 GiB settings are an example for one node, not a minimum sizing rule.

If the client receives SIGKILL, it cannot send the final Delete request. Use the sandbox ID printed on stderr to delete it through Conductor. A running Guest otherwise follows the native TTL and pause policy.

Quick Start uses the shipped shell inputs and rejects externally mounted site configuration;
use a separate configured instance for an E2B service, own templates or cluster.
It initializes an empty private volume once. It uses instance-specific credentials and the shipped native Linux shell filesystem to produce an offline Image Manifest Bundle. Disk-only exports and memory snapshots default to Manifest Bundles with native `@manifest` selectors. Keep the volume and its referenced base Bundles together for recovery. Use `docker stop ks-dev` for orderly shutdown and `docker start ks-dev` to reuse it. Use separate volumes for simultaneous nodes. For site-supplied native configuration, use the deployment path below.

## Prerequisites and release inputs

Use a native amd64 or arm64 Linux host with cgroup v2, usable KVM/TUN,
network namespaces, BPF/TC and userfaultfd. Production uses host systemd with
rootful Podman/Quadlet. Development can use rootful Docker directly, including
the cgroupfs driver; host node-infra units and Podman are not prerequisites for
that path. The same image runs systemd as container PID 1 in both cases. The deployment archive's `release.json`
records the selected support baseline; the shipped platform E2E exercises the
actual template. A successful systemd or generator probe alone is not VM or
recovery acceptance.

Choose the inputs needed for your path from the same aggregate version:

| Input | Use |
|---|---|
| `ghcr.io/kuasar-sandbox/node-infra:<version>` | Multi-architecture OCI image. Select and record the concrete platform manifest. |
| `node-infra-<version>-linux-<amd64|arm64>.oci.tar.gz` | Offline alternative for the same platform image, imported with `podman load`. |
| `node-infra-<version>-linux-<amd64|arm64>.docker.tar.gz` | Docker-compatible offline archive from the same OCI image; import with `docker load`. Available with `node-infra-v2`. |
| `node-infra-deploy-<version>.tar.gz` | Host tool, complete Quadlet template, runtime hooks, examples and this guide. |
| Matching workbench and `platform-<version>.tar.gz` (optional) | Development/acceptance environment and corresponding tests. |

Verify downloads through the existing GitHub Release asset size/digest fields.
`release.json` maps the image index/platform manifests, image configuration ID
and offline archives. The archive checksum, image configuration ID and manifest
digest identify different objects. Image component identities are also recorded
at `/usr/share/node-infra/image.json`.

For a managed host service, load or pull before startup, verify the resulting
platform/image identity, and keep `Pull=never` in the Quadlet template. For example:

```sh
sudo podman load --input node-infra-VERSION-linux-amd64.oci.tar.gz
# Or obtain the selected platform manifest from the registry:
sudo podman pull ghcr.io/kuasar-sandbox/node-infra@sha256:PLATFORM_MANIFEST_DIGEST
```

The image includes all node binaries and default boot assets. Conductor, Proxy,
Connector and their execution units form the normal startup chain; Telemetry
uses its native systemd enablement. Cache/Store endpoints come from the
node-level storage access layer. The deployment tool does not start those
external services.

## Prepare the default host deployment

For one instance on a host without a dedicated transit exit, keep the delivered
`Network=host`. No primary namespace, specially named ingress interface or
transit device is required. Conductor and Proxy listen on the native configured
addresses/ports using the host's existing network. Keep loopback UP and provide
usable routes, DNS, KVM/TUN, cgroup delegation and a private persistent directory.

The tool pins the local runner's actual network namespace in the instance's
private runtime directory; it does not assume that `/proc/1/ns/net` identifies
that context. Preflight verifies Podman's selected namespace, and startup/status
verify the main container against the retained handle. Run the tool and rootful
Podman in the same local host context.

The default planes are the primary network (Conductor API and Proxy ingress),
`sw0-switch` (vSwitch), and `mgmt` (management). Connector defaults to
`mgmt_extracts: ["mgmt:mgmt0:169.254.169.254/32"]` and keeps
`mgmt_services: ["169.254.169.254:80:127.0.0.1:19254"]`. Proxy and Telemetry use
native `proxy_netns: mgmt`; Telemetry enablement remains explicit.

Proxy's master opens the data listener in the primary network. Its workers,
backend connections and MMDS listener use MGMT, while Conductor supplies MMDS
policy over the native control channel. Customer xproxy worker connections use
that worker namespace; connections opened by a master extension use the master's
primary namespace. Do not put the whole Proxy service in `NetworkNamespacePath`.

The runtime assigns local service VIPs and per-interface `route_localnet` only
on verified instance management peers. Connector installs device-scoped floating
return routes. Preflight checks each actual management plane, including borrowed
namespaces; a pre-existing egress default route is allowed. The default layout
leaves the host's existing metadata VIP, routes and listeners untouched.
Primary API/data listener conflicts still fail. Explicit older native layouts
remain explicit; changing defaults requires a maintenance rebuild, not hot
migration or automatic rewriting of configuration files.

Provide reachable external Cache/Store endpoints and any file-backed artifacts.
For UDS, mount the provider-owned parent directory so a recreated socket remains
visible. Storage endpoints do not make arbitrary host files visible inside the
container. Host networking does not expose them automatically either.

The default Connector configuration omits transit. Proxy ingress, guest Exec and
MMDS/management communication remain available; ordinary guest internet egress
is not supplied. Enable the packaged native gateway through [Guest egress](#native-egress) when needed.

## Configure using native paths

The Quadlet file owns the image, namespace, devices, mounts, instance resource
limit and host service dependencies. Native files own component configuration;
there is no separate `node.yaml` schema.

| Service | Binary command | Base configuration |
|---|---|---|
| `node-conductor.service` | `node-ctl conductor serve` | `/etc/node-conductor/conductor.yaml` |
| `node-proxy.service` | `node-ctl proxy serve` | `/etc/node-proxy/proxy.yaml` |
| `node-telemetry.service` | `node-ctl telemetry serve` | `/etc/node-telemetry/telemetry.yaml` |
| `connector-vswitch.service` | `connector-ctl vswitch serve` | `/etc/connector-vswitch/vswitch.yaml` |
| `connector-egress.service` (optional) | `connector-ctl egress serve` | `/etc/connector-egress/gateway.yaml` |

For Host metrics, enable `node-telemetry.service` and add the standard
`otlp/host` receiver to the metrics pipeline in a Telemetry configuration
overlay under `/etc/node-telemetry/conf.d/`. Configure its HTTP transport as
`unix` and its endpoint as `/run/sandbox-telemetry/host.sock`, and select
the desired exporter. The service creates the parent directory with access for
the trusted `kuasar-telemetry` group. Host components inside this instance
use the socket directly. External Cache/Store services need the same protected
directory mounted with matching group permissions and `KS_HOST_OTLP_SOCKET`
set to its path in their mount namespace.

Conductor, Proxy, Telemetry and vSwitch start with their image base file, followed by sorted
`/etc/<component>/conf.d/*.yaml`. The launcher passes one explicit
`--config PATH[:PATH...]` value to the native loader. Maps merge recursively;
later scalars and lists replace earlier values, and overlay null removes an
inherited key. The vSwitch preflight and launcher both skip hidden files and sort visible YAML overlays by filename. All delivered Connector
files use YAML. Manifest retains `/etc/node-infra/manifest.yaml` as its native
single-file entry. Egress uses `gateway.yaml` plus its explicit `area_files`;
it does not participate in the `conf.d` merge.

Keep site policy in `50-platform.yaml` and instance bindings in
`90-instance.yaml`. Mount individual files or the `conf.d` directory, preserving
the image's base file. Customer Containerfile COPY uses these exact same paths.
Preserve `/opt/node-infra/bin/` sibling helpers and default
`/opt/node-infra/boot/vmlinux` and `sandbox-runtime.bundle` assets.

Supply the native domain/listeners, authentication/TLS configuration, encryption
key and Manifest endpoints for the deployment. The default internal API/data
ports are 3000/3001. Keep private configuration files root-owned and private.
The following are partial instance overlays, not replacements for base files:

```yaml
# /etc/node-conductor/conf.d/90-instance.yaml
api:
  domain: sandboxes.example.com
  listen: 0.0.0.0:3000
# Add the deployment's native encryption_key and API TLS/authentication settings.
sandbox:
  boot:
    overlay_diff_template: "mkfs://ext4?size=4G"
```

For ordinary image cold starts, the built-in `mkfs://ext4?size=4G` source creates
an independent writable overlay when needed; no pre-created filesystem file or
external `mkfs.ext4` command is required. Size it for the application. Use a
preformatted file only when explicitly choosing custom filesystem features, and
check its journaling/recovery tradeoffs in the [block-storage guide](https://github.com/kuasar-sandbox/sandboxer/blob/main/docs/block-storage.md).

Build workloads separately configure their native `builder.diff_template` and
source/publication dependencies. Named file artifacts use the native
`checkpoint.remote.ref_location_parent` mapping and corresponding directory
mounts. Boot asset discovery and snapshot compatibility remain native behavior.

<a id="cluster-attachment"></a>

### Attach this instance to a cluster

The packaged `examples/cluster/conductor.yaml` and `proxy.yaml` are native
configuration overlays. Mount or COPY them to
`/etc/node-conductor/conf.d/90-cluster.yaml` and
`/etc/node-proxy/conf.d/90-cluster.yaml`, preserving the image's base files.
Replace the Node ID, public domain, Registry endpoint and advertised addresses
for every instance. Keep the two endpoints distinct: Router reaches Conductor's
private plaintext API on 3000 and Proxy's private plaintext data listener on
3001. NodeLink has separate mTLS credentials. Restrict API/data access to trusted
infrastructure; public TLS terminates at Router or its load balancer.

Mount a root-owned private certificate directory read-only, in addition to the
delivered configuration mounts. For Quadlet, with the actual host path:

```ini
[Container]
Volume=/etc/kuasar/node-a/tls:/etc/node-conductor/tls:ro
```

For Docker, the equivalent binding is
`-v /etc/kuasar/node-a/tls:/etc/node-conductor/tls:ro`. The directory contains
`node.pem`, `node.key` and `ca.pem` from the cluster's trust configuration. Use
reachable advertised host addresses/forwarded ports when the container uses
bridge networking; a container-private address or unexposed default port cannot
serve an external Router. Do not mount credentials at a host-only path that the
Conductor process cannot read.

Keep a separate persistent `/var/lib/node-infra` for each Node and retain its
Node DB/encryption key. Share only the artifact backend or explicitly configured
named file locations required by portable templates. Configure the normal
per-instance encryption key and source/publication paths before startup; the
cluster overlay does not provision them. Registry/Router and optional Placer
run outside this node-infra container, with independently persisted Registry
metadata and their normal native role configs.

After starting the instance, check NodeLink attachment, install the tenant root
pair through its local admin socket, and apply the Group using `E2B_API_KEY`.
Connecting a Node alone does not install roots or Groups. Run native admin
commands inside this instance, for example `podman exec node-infra-node-a
node-ctl manifest-key list --socket /run/sandbox/node-ctl.socket`. Do not put
root secrets in command arguments or shared logs; use the trusted environment
or secret delivery already used for administration.

The [minimum two-node cluster walkthrough](https://github.com/kuasar-sandbox/orchestrator/blob/main/docs/cluster.md#minimum-cluster)
provides the complete root installation, direct `group apply`, exact Group
revision/current-registration publication check, Build and SDK acceptance.
`node-infra-ctl status` covers instance health; it does not certify a Group's
publication or template runtime eligibility. For runtime inventory changes,
follow the native [runtime selection diagnostics](https://github.com/kuasar-sandbox/orchestrator/blob/main/docs/cluster.md#runtime-inventory-and-selection-diagnostics)
and perform the normal node maintenance/restart before reopening admission.

### Resource pools and custom applications

Outer `CPUQuota`/`MemoryMax` bound the entire instance and all VM descendants.
Native resource pools describe the allocatable net budget; leave space for
management and Proxy processes. The packaged `examples/multi-pool/` includes
both Runner/Builder mappings and placement fragments. Set actual host CPU/NUMA
placement in those fragments when needed. Do not interpret host `MemTotal` as a
verified container budget.

The packaged `examples/extensions/` selects xconductor/xproxy with
`paths.conductor_executable` and `paths.proxy_executable`. Build them with the
SDK matching the base image, install root-owned executable files, and let
official node-ctl perform the native bootstrap. Private configuration is read
by the application; place environment settings on the actual component service
with a systemd `EnvironmentFile`. Versioned private file paths retain consistent
input across Proxy worker restart. Static `node-ctl config` checking does not
execute Configure/BindRuntime hooks; validate real custom startup and requests.

## Install and operate

From the extracted deployment package, copy `templates/node-infra.container`
to an instance file and replace its marked host binding values. Keep the
delivered permissions, namespace recovery mounts and lifecycle hooks. Set
instance limits under `[Service]`; prepare the referenced native configuration
files and directories before checking them.

Set `Image` to `sha256:<64-hex-configuration-ID>` or a digest-qualified registry
reference. Include the `sha256:` prefix even when `podman image inspect` returns
the configuration ID without it. For a customer image with baked configuration,
remove the corresponding configuration `Volume` entries or mount only the
individual site files: mounting a whole `conf.d` directory hides its image
contents. Retain the instance's data and recovery mounts.

```sh
sudo ./bin/node-infra-ctl install --name node-a --unit ./node-infra-node-a.container
sudo ./bin/node-infra-ctl check --name node-a --json
sudo systemctl daemon-reload
sudo systemctl start node-infra-node-a.service
sudo ./bin/node-infra-ctl status --name node-a --json

sudo journalctl -u node-infra-node-a.service
sudo podman exec node-infra-node-a journalctl -u node-conductor.service
sudo systemctl stop node-infra-node-a.service
```

Quadlet creates boot enablement from the source file's `[Install]` section.
`install` pins the host tools/hooks to a version below
`/opt/node-infra/releases/`. Installing a new package does not replace another
instance's pinned tools. Native service configurations are kept separately from
host instance records.

`check` validates startup inputs and unfinished recovery. `status` reports the
container, outer service, individual checks and `recovery.pending/error`;
`ready` is a separate result. Both return zero for their successful condition
and one for an unsuccessful check/not-ready state. A running container or a
Connector control socket alone does not establish available execution slots
or successful sandbox traffic. Admit workload only after actual node readiness
and the required business acceptance checks.

## Direct Docker development

Use the same immutable image and native configuration paths. The short entrypoint
recognizes Docker/Podman, verifies private cgroup v2 delegation, prepares private
bpffs when absent, protects global `/proc/sys` and `/sys`, and execs `/sbin/init`.
It does not bind the writable host cgroup tree or install a supervisor. This is
a trusted administrator privileged system container, not a tenant boundary.

With `IMAGE`, `CONFIG_ROOT` and `DATA_ROOT` set to the selected image and prepared
absolute paths (including all four `conf.d` directories and `manifest.yaml`):

```sh
docker run -d --tty --name node-infra-dev --pull=never --privileged \
  --cgroupns=private --network=host --cpus=4 --memory=6g --memory-swap=6g \
  --tmpfs /run --tmpfs /run/lock --tmpfs /tmp:exec --stop-timeout=420 \
  -v "$CONFIG_ROOT/node-conductor/conf.d:/etc/node-conductor/conf.d:ro" \
  -v "$CONFIG_ROOT/node-proxy/conf.d:/etc/node-proxy/conf.d:ro" \
  -v "$CONFIG_ROOT/node-telemetry/conf.d:/etc/node-telemetry/conf.d:ro" \
  -v "$CONFIG_ROOT/connector-vswitch/conf.d:/etc/connector-vswitch/conf.d:ro" \
  -v "$CONFIG_ROOT/manifest.yaml:/etc/node-infra/manifest.yaml:ro" \
  -v "$DATA_ROOT:/var/lib/node-infra:rw" "$IMAGE"
docker exec node-infra-dev /usr/libexec/node-infra/node-infra-runtime health
docker logs node-infra-dev
docker exec node-infra-dev journalctl --no-pager
docker stop node-infra-dev
```

For bridge, replace `--network=host` with `--network=bridge` and publish
`-p 127.0.0.1:23000:3000 -p 127.0.0.1:23001:3001`. Three instances use distinct
names/data/config directories and port pairs `23000/23001`, `23010/23011`,
`23020/23021`. Container bridge connectivity does not provide sandbox NAT.
Outer limits cover management, pools and VM descendants; native pool budgets
must leave management headroom, with native CPU/NUMA placement unchanged.

The image stop signal is `SIGRTMIN+3`. The 420-second runner budget covers the
ordered inner stop budgets; the production outer unit additionally allows its
recovery hook. The TTY supplies systemd’s console to `docker logs`. With privileged PID namespaces,
a completed halt may report exit 130; verify the network cleanup completion log
and resource results, not just the exit code. A forced stop is a different result
from normal internal cleanup.
`node-infra-ctl health --runtime docker --container node-infra-dev` is a thin
adapter to the internal health entry; `describe` and `check` work the same way.
No `node-infra-ctl install` is required for this Docker path.

<a id="native-egress"></a>

## Enable native Guest egress

Use this path when this node's Guests or image Builds need outbound traffic and
you want Connector to own Geneve decapsulation, ACL and NAT. The image includes
`connector-ctl` and its static sibling `connector-vpp`; no separate VPP installation,
plugin path or per-sandbox registration service is needed. Keep the default
management extraction for MMDS/Proxy traffic. Egress is a separate traffic path.

### 1. Prepare the site network and capacity

Use a configured site instance, not the `quickstart` profile. Start from the
matching deployment package's `examples/local-egress/`. The network owner must
provide a retained `egress` namespace containing a dedicated, connected and UP
`egress-uplink`, and a reachable upstream next hop. Keep the VPP gateway/SNAT
addresses out of Linux address configuration; do not also apply Linux SNAT to
those addresses. This prerequisite is the site's network allocation, not a
request to move its management or host-default-route interface.

An independent Gateway without `link.json` shares the primary network
namespace with the Worker. Assign different devices to their dedicated
interfaces. A local pair can use the same name in separate namespaces.

Size the instance for the gateway as well as Node pools and management. The
example gateway declares `heap_size: 4G` and `stats_size: 1G`; the Quick Start's
6 GiB whole-node trial budget is not a gateway/Builder sizing recommendation.
Set each Area/Pool's `max_connections` per outer access, plus CPU and memory,
for the intended workload. Set the external uplink MTU to the exact value in
`gateway.yaml`; startup checks that it matches.

### 2. Install the matching configuration

Copy `90-transit.yaml` into the existing site Connector `conf.d` directory.
Mount `gateway.yaml`, `area7.yaml` and `link.json` together at
`/etc/connector-egress`. Relative `area_files` resolve beside `gateway.yaml`.
The following values in the shipped example describe **one relationship**:

| Side | Matching value |
| --- | --- |
| vSwitch transit | `egress-tx`, `198.18.0.2/24:198.18.0.1` |
| Gateway attachment | `egress-rx`, `198.18.0.1/24`, peer `198.18.0.2`, locator `port` |
| Encapsulation | `geneve_locator: port`, `geneve_encap_eth: true`; switch `generation_bits: 4` |
| Policy selection | Area file `vni: 7`; Create/Build network request selects VNI 7 and gateway `198.18.0.1` |
| Uplink policy | `egress-uplink`, pool address `192.0.2.1`, next hop `192.0.2.2` |
| Node-owned pair | `link.json` uses empty `owner_netns`, `gateway_netns: egress` and the retained node recovery directory |

The node provisions TAPs. Reserve names such as `sw0-t1` through `sw0-t128`
for a 128-port `sw0` in the switch namespace. For shared Egress, keep the
host recovery directory private and owned by root (0700). Use matching
`runtime_dir` and `gateway_runtime_dir` values. If using the data volume,
choose a private subdirectory such as `/var/lib/node-infra/gw`. Outer cleanup
runs without that volume. Before creating the pair, the deployment checks that
the image can create or open the directory and acquire the Gateway lock there.
The volume root may resolve to a public directory in the image and fail this check.

Both the runtime directory and `owner.lock` must be on writable mounts.
A writable submount inside a read-only volume is supported. Keep `startup.conf`,
`pid` and `status.json` on the runtime directory's mount so the Gateway can
replace them atomically. Binding an individual output file prevents replacement.

Preflight hashes the same ordered Connector configuration bytes it parses.
Preparation checks that digest and the interface index and MAC address of any
dedicated Transit device before handing it over. If the deployment configuration
or device changes, repeat preflight and preparation. Gateway rules can still be
reloaded independently.

A local pair requires a ready switch throughout its lifetime, including when
using a shared Pool. With `transit_dev_addr: auto`, use a Gateway that reports
`local_receiver_lease` in `status.json`. The node waits until the active rules
accept the switch’s current lease and next hop. A rejected reload leaves the
previous rules in effect. A readiness timeout reports the last valid switch
failure reason, or a separate capacity error if a healthy switch has no
provisioned ports.

For multiple Nodes, the logical transit/gateway addresses can be reused inside
independent network namespaces, while each gateway has legitimate uplink/SNAT
resources and return routing. If several instances share one host primary
namespace, give each transit pair unique interface names in both the vSwitch and
link configuration, or use separate primary namespaces; fixed example names can
conflict when a device returns during cleanup.

Replace documentation addresses, destination allow rules, DNAT targets and pool
capacity with the site's actual policy. The example ends with deny; it is not a
permit-all Internet configuration. Keep transit and gateway attachment values
consistent. The generation setting belongs to vSwitch; there is no gateway
`generation_bits` option or separate `TransitMACFencing` configuration switch.

Add these bindings to the existing configured instance's Quadlet, using actual
host paths; retain its normal configuration, data and recovery mounts:

```ini
[Container]
Volume=/etc/kuasar/node-a/connector-egress:/etc/connector-egress:ro
Volume=/run/netns/node-a-egress:/run/node-infra/netns-inputs/egress:ro
```

For direct Docker, add the equivalent arguments to the configured instance:

```sh
-v "$CONFIG_ROOT/connector-egress:/etc/connector-egress:ro" \
--mount type=bind,source=/run/netns/node-a-egress,target=/run/node-infra/netns-inputs/egress,readonly
```

The host namespace handle must already exist. Do not combine this local transit
example with the separate `external-egress` catch-all extraction example. Node
preparation creates and records its dedicated transit pair; do not run
`connector-ctl egress link start/stop` independently beside this node. The
provided namespace and uplink remain owned by the external network provider.
For Quadlet, follow the normal [install/check/start sequence](#install-and-operate).
For Docker, add the mounts to the [site-configured Docker command](#direct-docker-development)
and check health inside that container. If it is already running, stop it before
recreating it with the same owned data directory and the additional mounts;
never start a second node against that directory. The gateway service starts
when `/etc/connector-egress/gateway.yaml` exists.

### 3. Select the Area in each workload

Installing Area 7 alone does not choose it for a Guest. At Create or Build
**registration**, supply the network specification through
`X-Kuasar-Sandbox-Network`, or JSON in metadata key `kuasar-sandbox.network`:

```json
{"transit_gateway_ip":"198.18.0.1","transit_geneve_vni":7}
```

The [template walkthrough](templates.md#first-application) uses
`KUASAR_NETWORK_JSON` for this value. The SDK repeats the Network header on
Trigger, which verifies equality with the registered network. A Builder header
containing only the registered `target` follows the same assertion rule; other
register-only inputs use the separate Register/Trigger recipe.
[Sandbox creation](sandboxes.md#outbound-network) shows the ordinary Create path.
E/S templates can retain network input; explicit current input can override it.
Image-only artifacts do not carry that Sandbox network metadata.
There are no `sandbox.network.transit_*` Node-default keys for these request fields.

### 4. Verify real traffic and operate the gateway

Check node readiness and the native gateway status, then run an actual Guest
request to an allowed destination and another to a denied destination. Test the
application's protocols, DNS path and MTU. A successful Proxy command proves
management access, not successful outbound NAT.

Use the instance you configured: the following prefix selects Docker's
`node-infra-dev`. For a Quadlet `node-a` instance, use the commented prefix
instead. The remaining commands are the same in both containers.

```sh
node_exec() { docker exec node-infra-dev "$@"; }
# Quadlet: node_exec() { sudo podman exec node-infra-node-a "$@"; }
node_exec /usr/libexec/node-infra/node-infra-runtime health
node_exec connector-ctl egress status \
  --runtime-dir /run/connector-egress/local
node_exec journalctl -u connector-egress.service --no-pager
# After editing the mounted gateway/Area files:
node_exec systemctl reload connector-egress
node_exec connector-ctl egress status \
  --runtime-dir /run/connector-egress/local
```

Compare `snapshot.configuration_generation` with the pre-reload value and read
`snapshot.reload_error` in the CLI result. Wait for a newly saved observation:
SIGHUP submission alone is not confirmation of policy activation. An advanced
generation with no reload error shows that the configuration was accepted;
verify the affected allow/deny traffic afterward. Rejected reload keeps the last accepted policy; interface recovery
can require controlled intervention. The status file exposes interface, context
and NAT observations. The read-only [egress status CLI](https://github.com/kuasar-sandbox/connector/blob/main/docs/egress.md#diagnostics-and-recovery)
reports the saved snapshot, its file modification time and age; it does not
establish live gateway health. Forward traffic
creates forwarding state automatically and protocol inactivity reclaims mappings/contexts; an API registration call per
sandbox is not part of this workflow. See the native [egress contract](https://github.com/kuasar-sandbox/connector/blob/main/docs/egress.md)
for pool capacity, timeouts, reload and failure behavior.

Operate a remote gateway independently. Configure either a dedicated transit
device or the shared Linux uplink below, following [Connector egress](https://github.com/kuasar-sandbox/connector/blob/main/docs/egress.md).
Omit local `link.json` ownership when the node does not own a local pair. An
existing site-managed Linux gateway remains the explicit integration option
below; it is no longer required just to supply an ordinary native exit.

## Explicit external management and egress

Bind only each referenced nsfs handle, read-only, at
`/run/node-infra/netns-inputs/<name>`. Do not expose the host's entire `/run/netns`.
For example, prepare the external `node-a-egress` namespace's exit device,
addresses, default route, forwarding and SNAT on the host, then add:

```sh
# Additional docker run argument; --mount fails if the source does not exist.
--mount type=bind,source=/run/netns/node-a-egress,target=/run/node-infra/netns-inputs/egress,readonly
```

The equivalent Quadlet binding is
`Volume=/run/netns/node-a-egress:/run/node-infra/netns-inputs/egress:ro`.
Use the native Connector overlay:

```yaml
mgmt_extracts:
  - "mgmt:mgmt0:169.254.169.254/32"
  - "egress:egress0:0.0.0.0/0"
```

Arrays replace the entire inherited list: keep the management item, with the
catch-all last. Only referenced names are imported. A supplied placeholder,
wrong namespace type or changed identity fails; unprovided named management
planes are created privately. External switch/port namespace adoption is not
supported. The applied record ties borrowed inputs to boot/generation and their
actual handles. The instance releases only its local reference and Connector's
own peers/return routes. Existing external devices, addresses, default routes,
SNAT and namespace handles remain the caller's property.

Customer networking uses native oneshot units and service drop-ins. See
`examples/network-extension/` in the deployment package. Its setup/teardown
owns only its named nft table, runs between network preparation and Connector,
and retains the base Connector `ExecStartPost` readiness step. An appended
post-start failure fails Connector and its startup dependents. The official
image includes nftables, with the distribution-wide flush service masked; derived images must include any other required tools
at build time. Never download packages during runtime setup.

## Optional namespace isolation and transit

Both choices use the same template/tool and are independent: host or explicit
namespace, each with or without transit. To isolate an instance, replace only
`Network=host` with `Network=ns:/run/netns/node-a`. Before `check`, prepare that
retained nsfs mount, bring its loopback UP and configure the required ingress
addresses/routes on any suitable interface name, for example `ingress0`. The
path must remain absolute, canonical and unlinked. Provide suitable DNS and
`/etc/resolv.conf`; joining a namespace does not create them. After reboot,
restore that external namespace before starting the instance.

To enable a dedicated transit device in either primary-network mode, explicitly
provide a native fragment (also shipped as `examples/transit/90-transit.yaml`):

```yaml
# /etc/connector-vswitch/conf.d/90-transit.yaml
transit_dev: uplink0
transit_dev_addr: "192.0.2.6/30:192.0.2.5"
transit_dev_mtu: auto
```

The selected device must exist in the primary namespace, have a stable MAC and
be DOWN before handoff. Never select an UP interface carrying host traffic.
Connector moves it into the internal switch namespace and returns the same
device DOWN during cleanup. Missing/empty transit performs no handoff or return
and records no fictitious device identity. The host owns device allocation;
this package does not manage VFs or deploy transit gateways. The same fragment
works through customer image COPY and runtime mounts.

To keep an existing UP Linux uplink in its primary namespace, use this
standalone fragment. Replace `eth0` and reserve the `num_ports` UDP ports
starting at the configured base. The `vni` and `tlv` locators use UDP 6081.

```yaml
transit_dev: eth0
transit_dev_mode: shared
transit_dev_addr: auto
transit_dev_mtu: auto
geneve_locator: port
geneve_port_base: 61000
```

Use a matching Connector and node-infra image with shared transit support.
Configure IPv4 and return routes in the primary namespace first. The actual
gateway determines source selection. Budget Guest MTU for the tunnel. Verify
both directions at your TC, CNI and NetworkPolicy hooks. Redirected packets
can skip later classifiers and normal Linux forwarding chains. Enforce policy
on a path the packets actually traverse. Managed local Egress keeps its
dedicated pair and can use a shared Pool uplink on the gateway side.

In `link.json`, set `gateway` to the dedicated receiving interface of a
Gateway attachment and match its interface MTU exactly. The switch end can
still use `auto` and the attachment can have a lower MTU. In the same
network namespace, use separate uplinks for a shared Worker transit and
an independent Gateway. They cannot both reassemble fragments on the same
interface and IPv4 address, even with disjoint ports. A single Gateway
can still share one uplink between Geneve and its Pool.

Check the process file descriptor limits inside the instance. Budget one
descriptor per reserved Geneve port and one per TCP port, UDP port and Echo
ID in a shared Pool. Allow additional headroom for reloads and diagnostics.

The network unit uses `vswitch start --reserved` to establish the switch
and leases. The API provisions TAPs asynchronously. Readiness requires at
least one available or occupied port. With automatic selection, changing
the IPv4 set between preparation and activation requires new preparation.
A fixed prefix selects only that address. The actual leased addresses are
reported in `transit_dev_addresses`. Additional Linux addresses after
activation remain available to applications.

The lease holder runs under `node-infra-network.service` and remains alive
when `connector-vswitch.service` restarts. Health checks cover the borrowed
identity, addresses, shared path and gateway status. After a device replacement
or lost lease holder, clean up with the original image and repeat preflight.
Recovery schema 3 stores the device in `shared_transit`. Cleanup leaves the
device in place with its original state and configuration. Older helpers
reject that schema. Stop and recover the old instance with its pinned tools
and image before changing modes or downgrading.

A managed gateway can keep its dedicated local pair while sharing the
outside Linux address. Provision the gateway uplink in the provider namespace
before preparation. With a local pair, provide the external gateway namespace as
an input. Preflight checks each borrowed device there before creating the pair.
Without a local pair it checks the primary namespace. Each borrowed gateway
device must be UP with exactly one usable IPv4 prefix. Health checks include
the real uplink carrier. Restoring carrier allows automatic re-evaluation.
Omit its address, MTU, Pool addresses and Pool next hop in the gateway
configuration and reserve the intended `snat_ports`. Schema 3 records
`egress.shared_interfaces` independently of `shared_transit`. The recovery
directory retains `egress-<generation>.json` alongside `connector.json`.
Every service start checks the gateway namespace, ifindex, MAC and IPv4 prefix.
After a hard stop the original image uses the retained namespace and recorded
program and device identities to remove its filters and private pairs before
releasing the local pair. The original device can stay DOWN for cleanup.
After a host reboot, recovery archives the matching generation's journal with
the Connector record and verifies both digests. For a local pair, recovery also
checks the recorded configuration, namespace identities, file identity and
digest before archiving `state.json`. If an identity differs, preserve the handles and
restore the original device before retrying recovery. Never remove an interface
by name alone.

For Docker with borrowed transit or shared Egress, explicitly prepare retained handles before the
first start. This optional path accepts a complete, never-started container ID
from the local rootful Docker daemon. It uses native host networking; ordinary
bridge development remains available with dedicated links. Keep the normal
image entrypoint, no automatic restart/auto-remove, and the three recovery binds.
Docker reserves `/run/node-infra-primary` for the helper's network namespace
handle. Keep site mounts off that path and its descendants.
Use a dedicated native cgroup parent so recovery can prove that all old consumers
have ended even when the caller dies immediately after `docker start`:

```sh
# Reuse IMAGE and CONFIG_ROOT from the configured Docker example above.
name=node-a
run=/run/node-infra/instances/$name
state=/var/lib/node-infra/instances/$name
sudo install -d -m 700 "$run/netns" "$run/bpf" "$state/recovery" "$state/data"
parent=/node-infra-$name
if [ "$(docker info --format '{{.CgroupDriver}}')" = systemd ]; then
  suffix=$(printf %s "$name" | sha256sum | cut -c1-16)
  parent=nodeinfra${suffix}.slice
fi
# Add the same native configuration/fixture bindings used by the direct example.
id=$(docker create --tty --name node-infra-$name --pull=never --privileged \
  --network=host --cgroupns=private --cgroup-parent="$parent" \
  --cpus=4 --memory=6g --memory-swap=6g --stop-timeout=420 \
  --tmpfs=/run --tmpfs=/run/lock --tmpfs=/tmp:exec \
  -v "$CONFIG_ROOT/node-conductor/conf.d:/etc/node-conductor/conf.d:ro" \
  -v "$CONFIG_ROOT/node-proxy/conf.d:/etc/node-proxy/conf.d:ro" \
  -v "$CONFIG_ROOT/connector-vswitch/conf.d:/etc/connector-vswitch/conf.d:ro" \
  -v "$CONFIG_ROOT/manifest.yaml:/etc/node-infra/manifest.yaml:ro" \
  -v "$state/data:/var/lib/node-infra:rw" \
  -v "$state/recovery:/run/node-infra/recovery:rw" \
  -v "$run/netns:/run/netns:rw,rslave" -v "$run/bpf:/sys/fs/bpf:rw" "$IMAGE")
sudo ./bin/node-infra-ctl prepare --runtime docker --name "$name" --container "$id"
docker start "$id"
sudo ./bin/node-infra-ctl started --runtime docker --name "$name"
# After normal stop or abnormal exit, use the recorded old generation.
docker stop "$id"
sudo ./bin/node-infra-ctl recover --runtime docker --name "$name"
```

The tool records the exact container/image, local daemon, dedicated cgroup,
namespace generation and pinned cleanup implementation. Recovery removes the
old stopped container by ID before releasing handles; a reused name cannot
redirect it. An interrupted daemon-side helper create whose outcome is still
unknown retains its journal and handles and reports that uncertainty. Do not
remove the pins or edit the journal to bypass it; inspect the recorded helper
and retry recovery if the helper appears after the daemon completes the operation.
If the helper remains absent, recovery can continue to refuse within the same
boot: an absent inspection result does not prove that a pending create request
has ended. Do not delete the journal or pins manually. Automatic retirement of
an absent helper intent requires a different boot and disappearance of the
entire old runtime directory.

## Stop, recover and replace an instance

Full-instance stop ends its running VMs. The platform first stops new placement
and completes any required Pause/Export. The shutdown path stops new task
creation, stops and confirms all Runner/Builder consumers, then tears down
Connector from the instance's main namespace. Stopping only Conductor does not
stop every independent runner unit; restarting a component retains its native
recovery behavior.

`node-infra-network.service` owns setup and `ExecStopPost` cleanup, including
partial setup failure. Connector's service owns its process and base readiness
step. The independent drain unit stops the applied native Runner/Builder pools,
including custom templates, and waits for their actual cgroups and VM consumers.
The reverse stop order is Proxy/Conductor and other producers, execution pools,
Connector, then network cleanup. Component restart does not tear down the switch
or stop existing Guests. Remaining allocated slots may be forced only after
producers and consumers have ended. Failed cleanup keeps the applied record.

For production recovery, a short-lived helper pins necessary namespaces and
private bpffs before PID 1. The main container receives `rslave` pins; ordinary
internal cleanup dismantles objects but leaves the host-owned pins intact. After
the old container and helpers have ended, the outer hook invokes the same cleanup
primitive with the recorded image/tool/generation/boot identity and releases its
own bindings. Changed current configuration cannot redirect cleanup. Older
schema-1 records continue through their pinned old tools and images.

The installed outer unit retains Quadlet's `KillMode=mixed`. Normal stop uses
Podman's image stop signal and the internal ordered shutdown, keeping storage
helpers alive until the container exits. If conmon dies, systemd kills the
remaining instance cgroup before recovery; this abnormal path terminates Guests
immediately. Sending a soft signal to the entire group could kill a FUSE storage
helper before PID 1 can finish shutting down. Recovery still checks that all
consumers have ended before releasing pins.

SIGKILL, `docker rm -f` and power loss cannot run internal teardown. Default
Docker without borrowed devices uses private kernel objects; the business data
volume does not contain live namespace handles. Borrowed transit requires the
explicit retained-handle prepare/recover path to guarantee return after hard
exit. Never replace a missing old handle with a new same-named namespace. Across
boot boundaries the host archives old journals separately; it does not treat old
JSON as a live reference. Automatic restart is disabled while recovery is pending.
Use status and the outer journal to identify failed production recovery, correct
the stated input, then retry:

```sh
sudo ./bin/node-infra-ctl status --name node-a --json
sudo ./bin/node-infra-ctl recover --name node-a
sudo ./bin/node-infra-ctl check --name node-a --json
```

Host preparation compares the dedicated Transit ifindex and MAC and the device
and inode of every external namespace against preflight. A mismatch prevents
handoff. Keep these inputs stable until the service starts. Just before the
first switch start, the service rechecks the dedicated device index, MAC and
DOWN state and records the handoff. Before that point cleanup leaves the
device alone. Afterward, recovery requires the original Transit device to
return DOWN. Its index may change when it crosses namespaces.

Before unmounting a namespace, the privileged cleanup helper uses `open_tree`
to record its underlying empty file. A retry after unmount can remove only
that recorded file. If inspection fails or a replacement is found, retain
the recovery directory for diagnosis.

Recovery validates actual resource results. Do not replace a missing transit
with a same-named device or remove retained namespace pins to clear an error;
those objects identify the old resources being recovered. The tool manages
component-created resources, while the host keeps ownership of its main netns
and allocated devices.

For an update, acquire/verify target assets, preserve workload state as needed,
stop and clean with the old inputs, then install the target unit/configuration,
reload, start and verify. Explicit rollback uses a selected previous image and
matching configuration, subject to native state compatibility. Image replacement
does not transfer running memory or change snapshot/migration-token formats.

## Acceptance with published inputs

The matching platform package includes:

- `basic.node-infra-deploy.sh`: default host/no-transit and explicit namespace/transit
  deployment, real guest Exec/Proxy/MMDS, cgroup limits, memory and E-only restore,
  host hard exits/helper interruption, resource preservation, conflicts and the
  other two network/transit combinations.
- `basic.node-infra-config.sh`: layered native configuration, SDK extensions and
  private service input, worker rebuild, two actual execution pools and partial
  startup failure cleanup.
- `basic.node-infra-lifecycle.sh`: two live instances, PID 1 and conmon hard
  exit/recovery, changed configuration, cleanup conflict/retry with missing BPF
  metadata, restart and stop isolation.

Preparation validates the matching deployment package and both archives when
using `node-infra-v2`; execution imports OCI into Podman and Docker archive into
Docker, requiring identical configuration and ordered rootfs diffIDs.
`basic.node-infra-docker.sh` exercises direct host/bridge startup, component
restart, real Files/Build/OTLP, normal/hard stops, snapshots, external MGMT/egress
TCP/UDP SNAT and failure rollback, cgroupfs, retained transit and three-instance
isolation. Preparation also creates a COPY-only customer fixture from the
selected image and prebuilt SDK helpers; execution consumes its sealed archive
to test copied configuration together with runtime fragments. The Podman
path uses the delivered tool/template. The guest
and extension helpers are prebuilt in the normal platform helper package.
Tests create only their own namespaces/devices/state; a failed cleanup retains
its recovery inputs and reports failure. They do not start a substitute
Conductor/Proxy beside the system container.

Use the public E2E runner's `--include 'basic.node-infra-*.sh'` selection in
workbench system mode or the target host. Missing inputs/capabilities fail
explicitly. Report native architecture, runtime/kernel versions and actual
passed/failed/skipped tests; each supported architecture needs its own KVM
evidence. See the source [test quickstart](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/main/test/QUICKSTART.md)
for preparation/run commands and [native App contracts](https://github.com/kuasar-sandbox/orchestrator/blob/main/docs/extensions.md)
for application integration.
