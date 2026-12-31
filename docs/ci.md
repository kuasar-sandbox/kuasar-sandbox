[English](ci.md) | [简体中文](ci_zh.md)

# Continuous integration

This contract owns cross-repository admission, source selection, execution and validation evidence. Component contribution guides reference it; runtime assembly belongs to [deployment](deployment.md) and publication transactions to [release](release.md).

## 1. Public caller and trusted control

The platform owns `ci-entry.yml`, `integration-tests.yml` and `integration-architecture.yml`. Component PR wrappers keep `ci-entry.yml@main`; GitHub resolves that trusted framework once per run. Every job, including admission, coordination, publication, finalization and cleanup, checks **the actual event repository before runner allocation**:

```yaml
if: github.event.repository.visibility == 'public' && github.event.repository.full_name == github.repository
```

A public workflow provider, candidate input or companion cannot authorize a private/internal/unknown actual caller. Such calls allocate no jobs and provide no successful acceptance evidence. PR CI for all six repositories schedules ARM E2E only on GitHub-hosted runners. Aggregate release validation may also allocate capability-matched supplemental ARM groups under the trusted profile policy. Runner integration and provisioning are documented under [ci/runner](../ci/runner/README.md).

Component PRs and platform forks use the trusted `pull_request_target` workflow on `main` for targets `main` and `release/vMAJOR.MINOR.x`. All public forks and upstream branches qualify for automatic CI when ready, regardless of the author's organization membership. Admission checks the current PR, public head repository, base and head SHAs and the ordered parents of the integration commit. It writes `kuasar/ci-exact-head=pending` to the integration commit. Drafts defer testing and merge conflicts block admission.

Same-repository platform PRs use `pull_request` and a local reusable workflow at the exact two-parent merge commit. This allows a framework change to validate its own prepare/run contract before it reaches main. Source, build, preparation and product execution receive read-only job tokens and no App secrets. All selected stages, including source/UFFD and performance, must pass before the integration result succeeds. Drafts allocate no product jobs. Component and fork callers retain their existing trusted admission/finalization.

The required `ci / finalize` job collects the complete platform PR result and rechecks the current source set before succeeding. It uses read-only API access; no separate commit-status publisher is needed.

An admission failure or deferred Draft must not complete the trusted finalizer successfully. The primary target branch ref is read again, as well as the PR metadata and ordered integration parents, so a cached PR response cannot validate an older base. Trusted finalization also reuses the current source-set validator to compare the effective companion declaration; unrelated prose edits do not invalidate the candidate. Each selected source/architecture stage must actually succeed; a skipped or neutral Actions check is not product validation. Server-side required-check configuration and the workflow result are separate controls and must be checked together. See [contributing](../CONTRIBUTING.md#ci-eligibility-and-external-contributions) for how to submit and update a PR.

App keys and short-lived control tokens remain confined to trusted admission/finalization and release-control jobs. Product/helper builds, source checks, preparation and E2E never receive the App key. Candidate execution uses fresh hosted jobs or a fresh owned Workbench instance for a supplemental E2E group. Public release sources are retrieved by selected tag; candidate branch/PR refs are admitted against automatically observed identities and transported as fixed run artifacts. Checkouts retain no credentials; the narrowly scoped Actions token is used only in trusted API/download steps. Publish has its own job and write permission.

Atomic changes can declare reciprocal companions in the existing PR-body marker:

```text
<!-- kuasar-ci-companions
kuasar-sandbox/orchestrator#227
-->
```

A marker occurs at most once and lists each allowed repository once. Companion PRs must be public, open and ready. Their head branches may live in public forks. CI checks the upstream PR head and merge refs against the current PR, its target branch and both ordered parents of the merge commit. Admission, execution resolution and finalization recheck them. The primary status never replaces a companion's own actual-caller qualification. A body edit requires a new head or draft-to-ready event; compare the run's plan with the current marker. Remove merged companions and rerun the remaining candidates. Finalization succeeds only if every selected stage succeeds and the admitted source set is still current. Skipped/cancelled/failed stages cannot authorize a merge.

## 2. Exact baseline and affected products

`source` mode reads the trusted platform base. `main` uses `releases/daily-preview.yaml` and its explicit predecessor. Maintenance branches use `releases/release.yaml` and its explicit Stable predecessor. On `release/v0.2.x`, a 0.2 Preview whose core version exceeds the maintained Stable version takes priority. CI tries that Preview and its explicit `previous_preview_version` before the Stable choices. Only missing or draft releases allow fallback. A published release that fails identity or asset checks stops resolution.

The selected aggregate tag’s own manifest fixes all six release-unit versions. GitHub release/asset IDs, exact names, size, digest and state fix the packages for this run; no historical validation record is read.

Ordinary source PRs keep non-candidate products, tests and helpers on that aggregate’s owner tags. A later main manifest cannot reinterpret the old version. Admitted candidate and companion inputs retain their normal affected-product and consumer coverage. New combinations undergo the separate exact-assets acceptance before publication. Runtime and kernel remain independent.

A reviewed dependency cutover is an explicit, narrowly scoped exception for a component upgrade that cannot yet form a validated aggregate. `ci/integration/dependency-cutovers.json` holds explicitly reviewed requests. When no request targets the primary repository/PR, normal aggregate baseline selection applies; a targeted request with stale identities fails closed. Only the existing trusted admission **base** may supply it; a candidate manifest, PR body or candidate copy of this file cannot enable it. Each request pins one exact primary PR (repository, number, target branch, base/head/integration SHAs) and published unit tags, source SHAs, Release IDs and the complete sorted architecture-package asset name/ID/size/SHA-256 digest set. Historical `SHA256SUMS` entries are ignored, not verified cutover inputs. Unknown fields, duplicate requests, extra companions, a stale candidate, incomplete/private releases and overriding the candidate's own release units fail closed.

A reviewed dependency-cutover request targeting the primary PR selects full product qualification even when the candidate changes only tests, documentation or checksums. A stale candidate tuple still fails in the resolver; it cannot fall back to a light lane.

A matched request adds those published unit sources through the existing maintained-delta machinery, rebuilds their linked/embedded consumers and runs the full owner source gates and E2E selection under the existing architecture capabilities and credentialed exclusions. The original aggregate remains the validated **binary baseline**; the new combination is a candidate, not an accepted aggregate. Its independent `dependency_cutover` plan evidence records the trusted platform SHA, configuration digest and exact request; selected dependency test pins use the existing `release` role. Acceptance rechecks that the current trusted branch still contains the same request and that tag, Release and asset identities are unchanged, in addition to the normal live candidate checks. Unrelated reviewed requests do not invalidate it. Enable only after the implementation has passed normal CI with the empty configuration, in a separate reviewed configuration PR; remove the request after the new aggregate supplies the normal baseline. Changed PR heads require a new reviewed pin, not silent reselection.

Missing baseline/ARM assets fail resolution with an explicit initialization requirement. The resolver never assembles component Latest versions or falls back to a full source build. Historical AMD64-only releases remain valid historical releases; they are not a dual baseline. See [first ARM initialization](release.md#first-arm-initialization).

Candidate and companion product inputs are compared against their baseline source revisions. A small explicit map selects standalone Go/native products and necessary linked/embedded products. Accelerator flatten changes rebuild `flatten-ctl` and the runtime that embeds it; `sandbox-init` changes rebuild the runtime used by guest tests. Runtime and vmlinux retain independent source identities and kernel selection reuses the existing Makefile input projection. Orchestrator `app/` and `config/` are product inputs. Documentation and test-only edits do not select component products.

Build may retrieve exact library sources needed by local Go replacements, without rebuilding every library repository's standalone binaries. Unmodified products remain byte-identical to downloaded baseline archives; candidate product hashes must equal this run's actual build outputs. This is not a claim that unrelated clean rebuilds are reproducible byte for byte.

Tarstream carrier changes also rebuild `sandbox-ctl` and `node-ctl` with the selected accelerator source. A newly encoded carrier must reach readers linked with the same library input; this does not select a sandboxer storage feature or change its source revision.

Sandboxer library changes likewise rebuild `node-ctl`, whose management and publication paths read checkpoint metadata. The orchestrator source selection remains unchanged. Working-set fixtures provide raw ext4 images through `diff_template` and leave active `diff` outputs absent; restore creates those outputs from the captured disk graph. Fresh active files follow the selected encryption policy, so local `off`/`auto` timing comparisons include active-file and carrier costs.

Product-impact selection also adds consumer tests: accelerator/runtime changes that rebuild `flatten-ctl` select telemetry cases, and sandboxer library changes that rebuild `node-ctl` select `orchestrator.resource-*`. These cases use the plan's exact test-owner revisions and capability-matched lanes; they do not select another main revision. Atomic harness/dependency fixes use the reciprocal companion declaration above to qualify their explicit joint source tuple.

### Documentation, manifest and tooling qualification before downloads

Source PR resolution compares the complete exact base, head and integration Git
trees for the primary and every admitted companion. Classification uses both
base-to-head and base-to-integration changes, independently of the published
release baseline. An unrelated older release delta cannot turn a documentation
or source-test change into a product E2E request.

| Lane | Admitted changes | Required checks | Product build / prepare / E2E |
| --- | --- | --- | --- |
| `docs` | Regular Markdown throughout the six repositories, plus the exact human attribution NOTICE paths | Changed documents and affected reverse references | Skipped |
| `manifest` | The two maintained platform release manifests, optionally with documentation | Existing release-plan and published-input validation | Skipped |
| `tooling` | The maintained CI/release syntax-only script and workflow allowlist | Parse changed blobs at both head and integration | Skipped |
| `source` | Supported unit/script tests, their explicit fixtures, and documentation selection/assembly inputs | Real source tests in the private Workbench; actual documentation delivery checks when selected | Skipped |
| `checksums` | A single Runtime, Sandboxer or Orchestrator candidate adding only managed Stable module checksums to `go.sum` | Published dependency identities, public checksums and readonly core Go compilation | Core Go compile only; native/prepare/E2E skipped |
| `full` | Product code/configuration/dependencies, real E2E cases and runtime libraries, or any unqualified input | Existing product and source acceptance | Retained |

`checksums` is limited to `guest-runtime`, `sandboxer` and `orchestrator`, with no
companions or mixed changes. Both base-to-head and base-to-integration must change
only `go.sum`, and head and integration must contain the same checksum blob.
Existing checksum records and their order remain unchanged; additions may name
only the exact managed Stable versions already declared in the unchanged
`go.mod`. The verifier checks that those dependencies have complete published
Stable releases, authenticates new hashes through the public Go module proxy
and checksum database, then resolves the managed build list and compiles the
candidate's core pure-Go commands with `GOWORK=off`, `-mod=readonly` and
`CGO_ENABLED=0`. It leaves the candidate's module files unchanged. Other changes
retain normal CI; a failed checksum qualification cannot repair the candidate or
fall back to a workspace. Existing required checks and result collection remain
in force, as does final release acceptance.

Documentation includes root guidance, contribution/security instructions, workflow
templates, and Markdown beside source, examples and build tools. Markdown under
`fixtures` or `testdata` is test input, except explanatory `README{,_zh}.md`.
The exact orchestrator/runtime rootless-containers NOTICE files remain human
attribution; arbitrary notice paths and upstream license payloads are not docs.
Documents must be ordinary `100644` blobs. Unknown repositories, unsafe paths,
symlinks, truncated trees and empty changes cannot qualify for a light lane.
Missing exact identities fail.

`source` covers the standalone Python/Shell test entry points and explicitly
listed test fixtures in `ci/integration/source_lane.py`. This includes top-level
`test/e2e/test_*.py` contracts and `test_*` library tests excluded from delivered
runtime inputs. Changed scripts execute their real entry point or discovered
unittest suite; an unregistered new test is not accepted on syntax alone, and a
missing tracked script is not treated as a deletion. Platform CI/release fixture
suites run when the platform changes or its selected source differs from the
validated framework. Otherwise, component changes retain the artifact-reader
and release-source compatibility checks that consume the selected component
inputs, without repeating unchanged platform fixtures.
Changed component Go tests, shared fixtures and source-gate inputs select the
complete component source gate. A change limited to standalone test scripts
executes those scripts and their declared fixture drivers without repeating the
whole owner unit/race/vet suite or unrelated native/helper builds. Adding Go tests
or shared fixture changes retains the complete owner gate. Documentation-only
companions do not select unrelated Go gates. Changes limited to platform test
scripts and documentation retain the complete CI/release fixture suites and
their changed-test entries, but do not select an unchanged platform native helper
recipe. Mixed implementation/tooling or shared fixture changes, full product
plans and aggregate acceptance retain their native recipe scope.
Privileged performance contracts run only for affected performance test inputs.

For current full source plans, the resolver-selected owners also define the
component source gates. A platform-only change keeps platform contracts and its
product/E2E selection without repeating unchanged component unit/race/vet,
release tests or helper builds. Component candidates, companions and changed
release tags retain their owner gates; an explicit dependency cutover retains
all owners. Historical plans and aggregate validation keep their existing scope.
The pinned Runtime archive reader remains a required platform input even for
pure Connector or Accelerator changes; fetching it does not select Guest gates.

Portable Go tests in the five component root modules may use `source` when the
Linux/amd64 source environment actually selects them. Unsupported architecture
suffixes or build constraints, ignored Go directories, nested modules and
tests that exercise real product acceptance retain full qualification, such as
`workbench/test-release.py`. Parameterized source-test helpers use their maintained
parent suite to construct and pass the required fixtures. Ordinary product
`.go` files remain product inputs even when the edit appears to be a comment.

Guide input declarations, migration metadata and the explicit documentation
assembler/package/consumer implementations also use `source`. Trusted classification
checks the declarations with the real parsers. The private source gate then uses
the six fixed source revisions to assemble and archive the selected documentation,
check navigation and fenced-code preservation, and compare the extracted English
and Chinese installation commands with their source bytes. It does not execute
installation commands or start product E2E.

Real `test/e2e/cases/` scripts, runtime libraries and their requirements, harness
entry points, product helper inputs and demo runtime inputs take precedence over
test-like names or the broad tooling allowlist and retain `full`. Product files,
`Makefile`, Workbench implementation, build input declarations and runner
capabilities also remain full. Any such change in the primary or a companion
overrides the lighter lanes. A source scope cannot qualify a dependency cutover.
`exact-assets` release acceptance always retains its complete product checks.

The remaining `tooling` allowlist is maintained in `ci/integration/tooling_lane.py`.
It includes CI/release Python and Shell, workflow/action YAML and action JavaScript,
component release tooling and the explicit shared helper/publisher paths. Scripts
may be `100644` or `100755`. Python compilation discards its code object;
Shell/JavaScript/Go use parse-only commands; YAML uses a safe parser and basic
structure checks. These host-side checks never execute candidate code. Tooling
syntax acceptance is not evidence that unit tests ran. Recognized test changes
use the `source` gate; other tooling changes still need their relevant unit or
contract results for review. Cutover data uses the trusted schema parser and can
only take effect in a subsequent product run reading the trusted base.

Policy and checking code come from the platform's trusted baseline, including
the platform companion's base when present. A candidate cannot add itself to the
allowlist. The first implementation PR is checked under its older trusted base;
the new policy only applies after normal acceptance. Classification precedes
baseline assets, source archives and build environments. The source lane retains
fixed executor/source transport and the isolated Workbench for real tests.
Its plan binds the primary and companion integration SHAs, roles and complete
head/merge change union; it cannot substitute older release tests.

The shared `ci/check_docs.py` rules check UTF-8, local links and anchors,
reciprocal pairs and English defaults. English-only documents remain valid.
Changed documents and unchanged documents referring to renamed/deleted/changed
targets are checked; unrelated documentation debt is not expanded into this
focused check. External access and translation completeness still require review.

Manifest qualification parses both maintained files at the exact head and merge
with the existing release parser: fields, unit tags, Stable/Preview versions,
predecessor ordering, pair consistency and maintenance-line ownership must be
valid. The existing aggregate reader authenticates declared published predecessors
and any already published selection. A historical AMD64-only predecessor keeps
its original x86 validation scope; this comparison reference is not promoted to
a usable dual baseline. Already published current selections and new declared
Workbench releases retain their complete architecture/asset requirements.
Published components use the existing
exact tag/Release/dual-architecture native asset checks. Published tags are reused as finished products without source/dependency body markers. New builds still fix current dependency inputs and require final combination acceptance. A new component tag, tag awaiting publication or draft is recorded as a
pending publication prerequisite, with its release source branch and selected
dependencies. Reuse against a pending dependency records the outstanding linked-
input verification. The release coordinator still freezes future source commits
and satisfies these prerequisites. This is release-plan validation, never a claim
that a future tuple has passed E2E; no component publication is dispatched here.

The existing finalizer accepts deliberate heavy-job skips only after successful
light evidence matches this exact source set, trusted policy, run and attempt,
and current PR/base/head/companion admission is rechecked. The source lane also
requires its exact plan, commands, test revisions and current successful Actions
producer evidence; its deliberate product skips cannot replace a failed source
job. The checksum lane additionally requires successful compilation evidence
from the current run and attempt, bound to the same classification and published
dependency identities. Missing, cancelled,
failed, empty or stale evidence cannot pass. Evidence retains the manifest plans,
published identities and pending prerequisites. Aggregate release `exact-assets`
always retains its complete E2E and Workbench acceptance. Record actual
`docs`/`manifest`/`tooling`/`source`/`checksums`/`full` Actions timings before claiming savings.
Rollback restores full scheduling without relaxing admission or required checks.

For a failed `source` run, use **Re-run all jobs** so classification and plan
evidence are regenerated for the new attempt. Reusing a previous attempt's
classification is deliberately rejected.



The Go EROFS runtime requires only init, envd and flatten-ctl inside its bundle.
New aggregate binaries omit mkfs.erofs. Historical archives may retain that
tool, and legacy runtimes still require its embedded bytes to match the selected
outer binary. The trusted reader selects this contract from flatten-ctl's linked
external go-erofs module record without executing the binary or requiring Go.
Host runtime packing, independent fsck and native control tests retain their tools.

### Capability-based E2E allocation

Plan schema 4 separates the required case selection from execution placement.
It discovers headers from all six selected owner trees and freezes case hashes,
requirements, the trusted `ci/integration/runner-capabilities.json` configuration,
its digest, executor image IDs, run/attempt and deterministic groups. Existing
schema 2/3 plans and published results keep their original ARM selection and
Workbench qualification meanings.

New source PR plans record `runner_policy: pr-hosted-arm-v1`. On ARM they
select only cases whose complete requirements are supported by an enabled
GitHub-hosted profile. Other ARM cases are recorded in the plan's exclusions
with their capability requirements. This scope applies to all six repositories
and their maintained branches. The executor matrix and required result set use
the same filtered selection. Historical plans without this marker retain their
original scope. Aggregate `exact-assets` plans use the complete capability
allocation, including supplemental ARM.

A profile declares architecture, runner labels, executor, resource budget,
priority, enabled state and evidence for every capability. `supported` satisfies
a requirement; `unsupported` records a known gap; `unknown` does neither. Among
profiles satisfying every requirement, public runners take precedence, then
priority and profile ID break ties. Every supplemental placement records at
least one known unsupported requirement for **each** enabled public candidate.
Within the selected scope, an unknown-only public candidate blocks allocation. Disabled or unavailable
resources do not make required cases optional. Case metadata cannot set labels,
images, commands, priority or credentials. Runtime-only containers cannot satisfy
`systemd`, `journald`, `podman` or `quadlet`, even when the enclosing host can.

Groups are formed by profile, suite and effective runtime. Their disjoint union
must equal the suite-selected cases after the plan's PR runner and credentialed
OBS exclusions. Public build, helper, prepare, source and performance jobs
retain their allocation. Both source and exact-assets modes prepare the union
once on public infrastructure. Preparation exports its already built runtime
image and binds the compressed archive digest; execution verifies the archive
and image config before loading it. No execution group rebuilds products.

Supplemental groups use the existing Workbench system launcher. Host Actions
steps verify and transport fixed inputs, then run the existing public E2E entry
inside the owned instance. Storage, snapshot and ARM image groups retain a
nested runtime-only container with no compilers or component source trees.
Each group gets a fresh temporary download/prepared/result directory and a unique
Workbench instance name, including on a reused self-hosted machine. Diagnostics
are uploaded before retained task files are deleted. Runner credentials and host
Docker sockets are not mounted into Workbench.
Startup capability checks run in the effective runtime, and results bind actual
runner name/OS/architecture/environment, run/attempt, profile/configuration,
prepared provenance and executor image. The architecture and final gates require
every nonempty group; failure, cancellation, missing results or identity changes
cannot become success. Empty groups allocate no runner and claim no E2E.
Partial reruns reuse successful artifacts only for the same immutable plan and
workflow run. Receipts retain their actual producer attempt; a new failed or
cancelled execution prevents collection even if an earlier result exists.

The existing same-repository framework PR entry resolves companion declarations
from its admitted event using read-only public metadata. It uses the same live
merge/head/base and branch checks before execution and final acceptance; caller-
supplied companion records remain forbidden on that entry.

Requirements must first be present in the selected component versions. A mixed
old/new source set fails instead of treating absent declarations as empty.
Wholly historical inputs retain the historical plan path; after a schema 4
baseline, requirement generation cannot be downgraded. Before activating a
capability marked `unknown`, record real product acceptance through the existing
prepare/run flow and update its evidence in the trusted configuration. There is
no recurring capability-probe matrix or automatic failure fallback. Combined
E2E coverage does not change artifact-only or single-instance native-full
Workbench qualification. See [runner integration](../ci/runner/README.md#capability-e2e-runners)
and [case declarations](../test/README.md#static-execution-requirements).

## 3. Independent architecture lifecycles

```mermaid
flowchart TD
  P["Resolve admitted plan"] --> XB["x86 native build"]
  P --> AB["ARM native build"]
  P --> S["Source unit/race/vet and UFFD"]
  XB --> XP["x86 prepare"]
  XP --> XE["Native x86 shards"]
  XE --> XR["x86 result"]
  AB --> AP["ARM prepare"]
  AP --> AE["Native ARM shards"]
  AE --> AR["ARM result"]
  XR --> G["Collect required results"]
  AR --> G
  S --> G
```

Each architecture builds on its native Runner (`ubuntu-24.04` or `ubuntu-24.04-arm`) through `.github/actions/workbench`, using the existing Makefiles and native recipes. The trusted resolver selects a published, qualified Workbench once per run and binds both registry digests, image config IDs and the framework SHA. Later jobs verify that selection, including the actual image architecture and release/source labels. Ordinary PRs still build only the admitted product delta and required helpers. Each lane prepares its immutable inputs once and starts E2E when its own preparation finishes. Shards, artifacts and results retain architecture/run identities and are explicitly collected.

Build mode uses the existing `workbench/workbench` launcher: ordinary UID, read-only root, no capabilities, no host Docker socket or KVM. Private sources are mounted at `/src`; the trusted framework is read-only at `/inputs/release`. `HOME=/work/home`, the short disk-backed `TMPDIR=/build/t`, Go/Cargo state and `/build/native-cache` are task-owned. Explicit CPU/memory budgets reach Go, Cargo, CMake and native `make` recipes; CPU quota alone is not treated as `nproc`. Publisher credentials stay in host orchestration. Trusted publisher validators and archive readers use separate uncached Workbench invocations before host validation/publication.

Go/native ELF and kernel `Image` checks, static-link and package-layout assertions remain required. Build helpers and packaging tools are native to the selected architecture. Workbench itself is built directly on the native Runner by the existing producer; it never builds itself.

`prepare-artifacts.py` checks archive path/type/mode/ownership, digests, required products and embedded runtime identity before composition. Different architectures never share an extraction directory. Source mode overlays all six exact test-owner trees and assembles one flat case directory with namespaced low-level libraries; exact-assets mode consumes that layout from the platform package. Both paths reject legacy owner runners and duplicate case IDs. The plan records test revision per owner and the trusted framework separately. Guest init identity comes from the validated runtime payload; a selected candidate init must match that payload, while an unchanged baseline runtime keeps its original embedded bytes.

FoundationDB `cluster-ctl` carries one fixed native closure: `bin/run-cluster-ctl`, ten private files under `lib/cluster-ctl`, and eight license/provenance files under `share/licenses/orchestrator/native`. The trusted framework pins their per-architecture SHA-256 hashes and modes in `ci/integration/cluster-native-runtime.json`; admission checks ELF dependencies and symbol versions without running products or candidate validators. Source builds take regular files from the owner's `bin/<arch>/cluster-runtime`, require its executable to match the selected `cluster-ctl`, and bind every attachment to that product's source identity. Archive admission, delta composition, public preparation and node-infra images retain the same closure. The launcher is an attachment, not a separate Go product. Historical products without FoundationDB dependencies remain valid baseline inputs; a FoundationDB-linked executable without its complete closure fails admission.

New aggregate manifests select only owner/unit tags. Cases, runtime libraries, helper source and guides come from those selected sources; guest-runtime follows the runtime tag and kernel inputs follow the independent vmlinux tag. The resolver checks repository, tag, commit and tree against actual clean sources and records the facts in `source-records.json`. Those commit identities are provenance, never independent input selectors.

Source CI admits the existing PR merge refs and trusted branch refs against automatically observed identities, then transports the fixed Git trees in `source-inputs.tar`. Build, helper and required source-check jobs restore that artifact. Noncandidate owners use their selected unit tags. Candidate and companion tests run even when the related-input projection selects no products and every product byte comes from the published aggregate. The product projection and independent kernel projection are unchanged.

Helper recipes may opt into selected builds with the exact line
`# kuasar-helper-selection: positional-v1`. The builder then passes the admitted
helper names after `ARCH OUTPUT` and requires exactly those native binaries.
The two-argument entry still builds the complete declaration for source gates
and older callers. Recipes without the marker retain complete-inventory
validation before selected files are copied. Source identity, declaration and
recipe hashes, architecture checks and artifact receipts remain mandatory.

For an owner without an admitted candidate, the selected tag must retain every case ID in the validated baseline. Missing cases fail explicitly and require a reviewed new-tag selection; source CI must not silently reduce coverage.

Aggregate consumers retrieve the manifest from the selected aggregate tag and obtain its exact package set by GitHub asset ID, size and digest. They do not read Release machine blocks, SHA256SUMS or historical Actions plans/jobs/artifacts. Old records are ignored. Required source inputs are fetched only by the corresponding unit tag, with runtime and vmlinux resolved independently; current main and component Latest never reinterpret an old aggregate.

The product contract is prebuilt products → `e2e prepare` → `<suite>.<case>.sh` → the shared public `e2e run`. The full filename is the case ID; its first segment is one of `basic`, `storage`, `image`, `network`, `sandbox`, `snapshot`, `orchestrator`, `builder` or `telemetry`. Internal CI shards group these exact files by suite. The plan records the selected files and architecture exclusions before execution.

Go builds use `ci/integration/go_workspace.py` to select each source's declared dependencies. Direct Sandboxer and Guest Runtime workspaces include their respective `cmd/sandbox-ctl` and `sentry` build modules when present. Cache keys cover the nested dependency locks. SDK-only consumers keep their existing module closure. The Linux/amd64 gate also builds Sentry independently with `GOWORK=off`. The generator checks module paths, actual local resolution and the complete `use` set, rejects extra `replace` directives, and never calls `go work sync` or rewrites `go.mod`/`go.sum`. Scoped Go entries preserve these selections for immutable historical helper/source recipes. Envd, versitygw and standalone standard-library archive validators keep their isolation; vmlinux does not join a Go workspace.

Source/helper build derives the complete helper inventory and recipes from the admitted owner declarations, then binds the contract to the input plan. The generic builder runs each owner's recipe with the fixed dependency workspace and rejects missing or extra outputs. Internal binary names, package paths and build targets remain component responsibilities. Preparation verifies runtime inventory, architecture, bytes and safe modes; it exposes declared environment aliases and `E2E_HELPERS_DIR` without compiling anything. Required case capabilities, including the static no-libc cgroup probe, remain checks rather than the complete allowed inventory. Release packaging carries both helper architectures with matching runtime inventories and no source proofs. Public prepared workspaces retain runtime fields; current CI results obtain test revisions from their current plan. The same earlier build stage fetches the complete Demo SDK wheel closure for Python 3.12 from `test/demo/requirements.lock`; all versions and wheel hashes are fixed. Release packages include both architecture wheelhouses. Preparation consumes those binaries and supplies manifest archives, the guest flatten fixture, resolved image IDs/digests, orchestrator base images and the Demo SDK installed with `--no-index --find-links` and `--require-hashes` from its local wheelhouse. Missing or changed wheels fail before installation. Provenance binds package names, versions, wheel hashes, lock identity and the installed file tree. It invokes the same public preparation entry used for a downloaded release and verifies that existing product/test inputs were not changed. Capture helper tests remain in the independent orchestrator source gate. The prepared workspace contains `bin/`, `test/`, `fixtures/`, `images/`, license/material files and `provenance.json`. Real Build, flatten, snapshot, publish and restore operations remain in focused product cases.

The E2E job checks out only the trusted executor, downloads its prepared target and verifies all files/modes before and after execution. It does not check out component sources or invoke product Go/Cargo/kernel builds. Each shard owns a short disk-backed mutable directory; Unix sockets, direct I/O, Docker configuration and performance output stay outside immutable inputs. Source-dependent connector/sandboxer/orchestrator unit/race/vet, real pinned-BPF stats, ENOSPC, Collector/usage harness regressions and UFFD source benchmarks run in a separate required source job. Source-mode x86 sandboxer/platform also retain the existing A/B/C/D `off/auto × cold/warm` working-set smoke in an independent performance job using the same prepared product bytes.

Orchestrator source protocol v2 uses five independent stages: ordinary tests,
explicit race cases, databases, services, and vet/helpers. The race stage calls
the frozen owner entry once and compiles only packages containing `TestRace...`
cases. Ordinary and race test filters are disjoint; real database functional
checks do not imply race instrumentation. The platform retains the historical
v1 reader for older selected sources without reinterpreting their evidence.
Source-gate selection helpers remain source-only inputs and do not select
product builds. The complete stage set and current successful producers remain
required at finalization.

The shared `ci/integration/race_cases.py` selector is supplied to component
source entries as `KUASAR_RACE_CASE_RUNNER`. Maintained Connector and Sandboxer
entries use it for explicitly named `TestRace...` cases; their ordinary tests
exclude that prefix. Guest Runtime uses the same selector after its original
Make test/vet recipes, with disjoint ordinary/race filters. Old Guest revisions
without case marks keep ordinary coverage and do not trigger a whole-tree race
run. A marked case, started subcase or selected package that fails, skips or has
no final result fails the race gate. Real BPF/native functional checks retain
their required build contexts and privileges; those alone do not require race.

The complete source gate runs in an independent Workbench system instance on native x86, including the compilers used by its mixed unit/race/vet and real privileged checks. The trusted host restores the sources bound to `plan.test_revisions` from the admitted run artifact; the instance receives a private copy at `/src` and no host Docker socket, credentials or ordinary build cache. Existing owner scripts and Make targets remain authoritative at each exact test pin, including published older layouts. They execute as an ordinary user inside that instance so unreadable-file and privilege-refusal checks still run. The source process and its children retain the Hosted affinity policy: select allowed CPUs using the declared `KUASAR_BUILD_JOBS` budget, within the instance CPU quota. Its private sudo configuration preserves the original explicit privilege transitions; only the existing TAP/netns performance fixtures run through `sudo make test-perf-tools`. The user can access only the instance's Docker socket, and no host account or policy is changed. Real `sudo`, systemd, BPF, mount namespaces, UFFD and private Docker retain their original flags and assertions. TAP and network namespaces are required before the gate starts. Results retain framework/test/image identities, individual commands, exits and timings; failure evidence is collected through the owned-instance cleanup. Product, independent helper and release builds use ordinary-UID build mode. Host bootstrap retains orchestration and product-execution prerequisites, while the Workbench producer builds directly on its native runner.

CI supplies root privileges and the trusted tool path directly when launching selected prepared cases. Only explicit prepared inputs cross `sudo`, including the private state directory; execution does not consult a generated owner-runner registry.

All nonempty lanes prepare inside a runtime-only container with no Go, Rust or C/C++ compilers and no component source trees. The full storage and snapshot suites also execute there, covering non-KVM and KVM contracts; applicable native ARM image cases use the same boundary. Cases requiring systemd run on the selected native host or in the selected Workbench system instance. Trusted preflight and result records bind the immutable runtime image ID and the verified absence of compilers/source trees; static zero-case lanes do not count as product acceptance. Container inputs are read-only and mutable case/output directories are separate.

Failures in `snapshot.read-recovery.sh` retain the case, phase, failing line and bounded fixed-vocabulary error evidence in the job log before cleanup. Diagnostics preserve the original test exit status.

The existing `make test-release-tools` entry also runs frozen source-set release validation when the source CI context or either materialization document is present. Both `.source-plan.json` and `.source-checks.json` are then required. It accepts the original `source` and `exact-assets` plans and binds their unchanged plan ID and clean trees, then generates and verifies each compiled owner’s Go workspace. Components retain their selected tag identities; candidates retain their admitted refs. In `exact-assets`, the unpublished platform source instead binds the original repository, commit and tree to the staged selection, fixed run input, materialization receipt and helper declaration. It verifies these inputs before invoking each selected component's original `make test-release` serially; for full source plans using schema 3 or later, these gates run for the resolver-selected owners. Source-scoped plans select release gates and native recipes from the admitted changes. A platform candidate does not add unrelated component source gates. Historical plans and aggregate exact-assets plans retain their complete source-set contract. It also executes the selected owners' declared native helper recipes, verifies exact outputs and records commands, exits, declarations, dependency identities and binary digests under `KUASAR_CI_DIR`. Sources and workspace inputs must remain unchanged afterward. Published helper reuse reads runtime fields only; historical plans and producer records are not queried. Aggregate exact-assets jobs do not schedule these duplicate source checks. This native source regression does not replace architecture build, prepare or E2E validation.

Standalone `make test-release-tools` keeps its platform tooling scope and explicitly reports when no frozen source-set run was requested. For a local, already materialized source set, use `make test-release-source-set ORG=<fixed-source-root> RELEASE_CHECK_OUTPUT=<fresh-evidence-directory>` with the selected toolchain environment. This explicit entry always requires both admission documents and never retrieves new sources.

### Source check groups

Current PR callers schedule nonempty source tasks by repository responsibility:
`owner-platform`, `owner-connector`, `owner-sandboxer`, `owner-accelerator`,
`owner-guest-runtime` and `owner-orchestrator`. The selected Orchestrator v2
contract further identifies normal tests, explicitly marked race cases, database
contracts, service contracts, and vet/helper checks. Each task retains its
original command order and the 2 CPU/8 GiB budget. Platform documentation and
UFFD checks belong to `owner-platform`.

`run-source-checks.py --group all` remains the complete compatibility entry.
The reusable workflow keeps `source_check_groups: false` as its compatibility
default; `ci.yml` and `ci-entry.yml` select the owner schedule. New schedules do
not generate SOURCE A/B buckets. The old A/B reader remains for already recorded
plans: A held multiple platform/component checks and B held Orchestrator. The
following measurements document that historical rollout, not the current owner
or explicit race-case policies and not a recommendation to restore letter buckets.

Two paired real Actions measurements used identical selected component sources,
case inventories, complete commands and immutable Workbench image within each
pair; the candidate trees differed only in the caller's group flag. Both pairs
were fresh cold builds without a restored writable source cache, including the
repeat. These first-attempt samples measure final workflow feedback and total
job minutes, not the historical command model or later fault/retry costs.

| Pair (all / A+B) | Final feedback | Total job minutes | Feedback / cost change |
| --- | --- | --- | --- |
| [38543260895](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/38543260895/attempts/1) / [38543242866](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/38543242866/attempts/1) | 37:43 / 25:28 | 99.467 / 104.550 | -32.48% / +5.11% |
| [38549209231](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/38549209231/attempts/1) / [38549216882](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/38549216882/attempts/1) | 44:09 / 27:06 | 108.983 / 110.450 | -38.62% / +1.35% |

The later cancellation of pair 2's grouped run is a separate negative test;
its current run conclusion must not replace the successful first-attempt
measurement. These historical SOURCE measurements do not establish current owner, aggregate
or Workbench delivery-contract savings.

Every supported schedule binds results to the exact plan, complete original
command coverage, Workbench image, successful cleanup, and current Actions
producer job and artifact IDs. The union of group commands must cover every
selected command exactly once. Artifact names include run, attempt and group; they never
overwrite another attempt. A failed, cancelled, missing or duplicate producer
blocks finalization. A successful earlier attempt is reusable only while it
is the latest producer for that group and still matches the current plan;
rerunning that producer invalidates its older artifact. Scheduled groups cannot
share an instance or machine. Rollback selects `all` without removing these checks or
altering release selection and required-check rules.

Actions may give a carried successful job a new ID in a partial rerun while retaining its original execution timestamps, runner and steps. The shared reader traces such a view back only to the matching latest preceding successful execution; a genuinely newer running, failed or cancelled producer still invalidates old evidence. The same rule covers source groups and Workbench runtime groups, ARM, staged inputs and the validation job.

### Product E2E and Workbench delivery contracts

Product E2E runs once per selected capability and suite. PRs use hosted x86
and hosted ARM. Aggregate release validation also uses supplemental ARM.
Hosted x86 and supplemental ARM use owned Workbench system instances; hosted
ARM uses its declared native capability subset. Source PRs reuse the selected published
Workbench version. Aggregate groups load the original native Workbench archive
from this stage and verify its byte digest, image ID, architecture and source
revision before execution. They do not rebuild an execution image. Groups that
require a source/compiler-free runtime still use the verified clean child image.

The separate `Workbench offline delivery and isolation (x86_64)` task tests
the delivery environment: import identity, complete offline preparation from
empty private Docker/Podman state, native preflight, owned networking, isolation,
lifecycle and cleanup. It records planned cases without claiming to run product
cases a second time. ARM no longer schedules a separate archive/image-identity job. Publication binds
the existing supplemental ARM product results to the same staged image, archive
and source. Hosted ARM native cases retain their capability subset; historical
artifact-only results and accepted stages keep their original recovery rules.

Publication joins these delivery records with the existing product E2E results.
Every ordinary x86 case must occur exactly once in successful product evidence,
in the same staged Workbench image, with the exact plan and product/test source
identities. Product and offline preparation must also report the same content
IDs for every selected external dependency image. A mutable tag resolving to
different contents cannot qualify delivery, even when its reference is unchanged.
Missing, failed, native-host or other-image evidence cannot satisfy the delivery
runtime requirement. Offline preparation and isolation remain
independent requirements. Editing only the delivery controller
`workbench/test-release.py` or either Workbench usage guide does not select new
native image builds; image inputs,
the native qualification driver and unknown Workbench inputs retain their gate.

New workflows do not expose or schedule Workbench A/B groups. Their mixed suite
buckets duplicated complete offline preparation and had no separate validation
topic. Historical `workbench-groups-v1` and older complete results retain their
original readers and publication recovery checks. Recovery accepts one complete
generation of producer names, never a mixture that could hide a failed task.

For repeated same-source qualification, aggregate dispatch also accepts
`validation_only=true` (default false). It still requires main, the exact current
selection and an unpublished version, and runs the required builds and package execution
checks, stage verification, human body limits and registry-input verification. It
stops before registry/Release writes and retains this run's artifacts under their
existing expiry for failure/rerun tests. Its `Validate aggregate <version> @<sha>`
identity and per-run `aggregate-validation` concurrency key let independent `all`
and grouped validations coexist with ordinary publication. Validation runs,
including the former `[validation only]` suffix titles, never count as active
publications, publication retries, recovery candidates or successful publication
baselines. Ordinary publication and delete-preview retain their shared
`aggregate-mutation` lock. Validation checks that the version is unpublished both
before and after the archive, publication-body and registry-input consumers.
The second check runs immediately before success reporting and fails if the API
then reports a published release. This is a final API observation, not atomic
exclusion of publication after that observation. Compare `all` and grouped inputs on the
same selection while it remains the exact current branch HEAD; do not substitute
these pre-publication timings for real publication end-to-end benefit. Finish the selected release through the normal
publication mode, and never rerun producers behind already published grouped
evidence merely to obtain a benchmark.

Groups sharing a host and Docker daemon import the same staged Workbench image ID only once, with a process lock around the first import. Every group still verifies archive bytes, native architecture and source labels, owns its container and outputs, and imports again if the image disappears. The Runtime reader retains its existing pinned download.

### node-infra delivery and acceptance

The `node-infra-v1` aggregate contract adds two native OCI archives and one
architecture-independent deployment package to the existing `workbench-v1`
assets. Historical contracts keep their original asset sets. node-infra is a
main-repository deliverable; the six component release units remain unchanged.

CI reserves `basic.node-infra-*` for aggregate release validation, including
Daily Preview and Stable. Source PRs across all repositories skip these cases.
For each architecture, the aggregate workflow packages the selected platform
image recipe, component artifacts and Workbench-built runtime helper. The
`exact-assets` E2E plan tests those staged artifacts through the public
prepare/run entry and the existing capability routing.

The deployment document binds the aggregate version, component tuple, native
manifest/config identities, archive hashes and multi-architecture index digest.
Publication preserves those OCI bytes, verifies anonymous registry readback and
rejects conflicting existing tags. Native Workbench qualification uses private,
initially empty Podman storage and delegated Quadlet services. Historical hosted
ARM artifact-only evidence retains its original scope; new releases use the
existing supplemental ARM product execution to verify image identity. Supplemental execution may
install Podman into its owned older Workbench before testing. This compatibility
preparation is separate from the staged Workbench's offline release gate.
See [node-infra deployment](node-infra.md) for the delivered interface.

## 4. Daily and Stable

`exact-assets` is callable only by the public platform aggregate workflow. Its temporary plan fixes the selected manifest and complete fifteen-package stage: platform, twelve component archives and two Workbench image archives. It selects no product or helper rebuilds during acceptance. Both architectures run the necessary package, installation, startup, combination and Workbench checks using the exact staged bytes. Duplicate component source unit/race/vet jobs are skipped and reported as skipped; normal source CI keeps those gates.

Publish verifies successful current architecture and Workbench results against the stage, uploads those bytes unchanged, and reads back GitHub asset metadata and GHCR image content. Human Release notes come only from the channel manifest. Plans, hashes and results are temporary workflow state; no machine records or independent SHA256SUMS are published. A retained successful stage can resume publication when its version and bytes match. Already public content is confirmed read-only; conflicts fail without replacement.

## 5. Native cache

`ci/native-cache/native-cache.sh restore-or-build` handles:

- guest `vmlinux`;
- guest `envd`;
- RocksDB headers and `librocksdb.a`;
- patched `cloud-hypervisor`;
- Connector's fully static `connector-vpp` executable, native build receipt and license materials.

Cache entries live at `$KUASAR_NATIVE_CACHE_ROOT/v3/<arch>/<component>/<input-hash>/`. The Workbench action transfers native entries, Go modules/build cache and Cargo registry/Git/material downloads through Actions cache, subject to the caller's runtime cache permissions. Keys include architecture, exact candidate producer identity and declared build coverage. The candidate namespace binds the actual PR, companion, product, test/helper and kernel inputs. Both exact keys and restore prefixes separate helper builds, selected product sets and release units, so an immutable partial entry cannot occupy another build coverage key.

After restoration, the cached Workbench action runs `go clean -testcache` before owner commands. This expires previous Go test results while retaining compilation and module caches, so restored success cannot replace the current job's tests. The command and its exit status are recorded in the Workbench receipt; failure prevents owner execution and still runs the existing cleanup.

Actions cache storage and access belong to the caller repository and ref under GitHub's cache rules; equal keys do not share storage across repositories. A main-branch dispatch with candidate inputs remains candidate-scoped. Trusted cache writes require clean, exact public source commits on the corresponding main histories, admitted before source execution; that decision is retained outside candidate mounts. Existing trusted main/release invocations provide the write path when their runtime cache scopes permit it, using their existing permissions. Publisher executables never consume candidate or build caches.

Aggregate helpers restore clean Git trees from the same selected unit tags as products, using the fixed source artifact. Runtime release freezes the same host receipt before installing verified prebuilt assets, so generated binaries and notices are not mistaken for modified source. The original asset validation and actual toolchain/recipe cache keys still apply.

Component `pull_request_target` jobs have read-only cache access. An attempted save can report `cache write denied: token has no writable scopes` while the cache action step itself succeeds. That outcome is not a successful save. Workbench receipts record the requested cache identity and restore outcome; they do not confirm a write. Cache acceptance requires an actual successful save in the intended repository/ref, followed by restoration in a fresh job and validation of the exact products and packaging materials. A writable cache in another repository or event does not establish that path.

Native keys cover recipe, patch/configuration, upstream content, architecture, actual compiler/linker/ABI and meaningful flags. Workbench image and framework identities remain in provenance without treating a daily image label as a compiler input. Synthetic import and kernel build defaults use reproducible identities/dates; explicit overrides remain significant. Fixed container paths retain meaningful Cargo source and linker identities. Random task directories do not enter the Actions cache path version. Entries are published with checksums and atomic rename, then validated again before restore. A miss builds using the original recipe; a matching damaged entry fails instead of silently rebuilding or repairing itself.

EROFS writing uses the Go generator; project patches, mkfs builds and their native-cache component are retired. Runtime bundle packing uses the host mkfs preinstalled in Workbench. Trusted reader tooling exports the pinned Workbench fsck/dump binaries and license, verifies their source pin and CLI capabilities, and does not rebuild or export mkfs. Existing artifacts remain readable.

Envd retains its matching Go workspace source context. Cloud Hypervisor retains the patched source tree, original build report, linker map, Cargo lock/metadata/source manifests and license inputs; Cargo registry/Git and verified release-material downloads are restored alongside native entries. A restored package is validated against those exact materials without substituting old evidence or silently recompiling. Incomplete legacy cache schemas miss. Repository patch files remain from the admitted source set, and standalone package validators retain access to the exact selected Git objects.

Build and restore of the same key hold an entry lock. Each component retains its four most recently used keys by default. Reclamation only removes entries beyond the protection period whose locks can be acquired without blocking. Cache tests:

```bash
make -C kuasar-sandbox test-ci-tools
```

## 6. Hosted prerequisites and evidence

Ordinary component/helper compilation, build-time tests and release packaging use the selected Workbench. Host orchestration supplies source admission, artifact transport and publication. Trusted EROFS/runtime readers are exported from the pinned trusted Workbench without recompilation to compiler-free prepare/E2E jobs; those jobs retain their existing runtime dependencies and architecture/capability declarations.

`artifact-x86` supplies Docker/systemd/cgroup v2/KVM/UFFD/netns/BPF; `artifact-arm` supplies the declared non-KVM execution profile. The x86 VM bootstrap keeps its existing per-job KVM udev/group setup and verifies actual KVM/UFFD access. Missing required capabilities and failed assertions fail the job. Workbench receipts bind image acquisition, resources, commands, exits, cache scope and cleanup; GitHub job/step timings provide restore/save and transport costs. Only owned instances are stopped. Diagnostics reject escaping symlinks and special files before host artifact upload; cache/output state is removed after evidence is retained.

Run evidence uses `integration-plan-<run_id>`, `integration-provenance-<arch>-<run_id>`, `integration-shard-<arch>-<group_id>-<run_id>`, `integration-architecture-result-<arch>-<run_id>` and `integration-validation-<run_id>`. Source groups use `integration-source-result-<run_id>-<attempt>-<group>`. Attempt identity is not a universal filename suffix: use the result's provenance and current successful producer checks described above, rather than the name alone. The final validation artifact is replaced on rerun.

Provenance includes baseline asset identities, product origin/hashes, exact source/test/framework revisions, embedded payloads, actual tools/native keys, helper and fixture hashes, modes and predeclared case selection. Independent working-set results use `integration-shard-<arch>-performance-<run_id>` and are uploaded from `results/performance.json`; clean preparation/execution results include their verified runtime environment. Result records include selected cases, exit codes, timings and the prepared provenance digest. Aggregate cleanup removes large build/prepared/stage transfers, retaining validation metadata for seven days. Raw credential-bearing runtime state is not uploaded.

Local contract checks: `make test-ci-tools test-release-tools test-perf-tools` with trusted EROFS readers and `KUASAR_RUNTIME_READER`; component release/workflow and fixture checks retain their existing entries. Developer `make test-e2e RELEASE_DIR=... E2E_WORKDIR=...` wraps the same public prepare/run pair without compiling products or helpers. Source build, helper and performance targets remain independent. Offline/fixture checks and native prechecks do not establish actual public-runner acceptance.

### Artifact transport and supplemental executor

Supplemental self-hosted E2E restores its fixed sparse executor from a small same-run capsule produced by the trusted resolve job. Git packs the original commit, tree and blob objects into a fresh repository with no copied remote configuration or credentials; export attributes cannot rewrite or omit tracked bytes. The resolver passes the archive SHA-256 and expected Git tree through workflow outputs. Before any capsule code runs, bootstrap verifies that hash and the exact workflow SHA; restoration then checks the commit/tree, all Git objects, clean tracked files and unchanged sparse scope. Symlinks, gitlinks, special modes, oversized archives and unsafe paths fail closed. The pinned official download action has a five-minute bootstrap limit and restoration has three minutes. Hosted E2E retains its normal checkout. This avoids repeated Git connections and lazy fetches on supplemental runners; prepared products still use the bounded local downloader below.

Artifact acquisition in the architecture jobs uses the local same-run download action. Each attempt has a 600-second wall-clock deadline starting before metadata resolution and covering response headers, transfer, compressed SHA-256 verification and extraction. Each retry uses a fresh signed URL, connection and private directory. The first retry waits 15 seconds and subsequent retries wait 30 seconds, or longer if requested by the server and the delay fits the remaining time. Transient failures can retry until the workflow step or job times out or is cancelled. Artifact IDs, producing jobs, sizes and digests are frozen after the first successful metadata response. Authentication, certificate, identity, digest, archive and unknown errors stop immediately; only typed transient transport failures and deadlines retry. Cancellation kills and reaps the worker before cleanup, and a verified directory is promoted only after the complete selection succeeds. Downloads of prepared architecture bundles use the enclosing job deadline. Other download steps keep their configured time limits. Logs contain phase, attempt and elapsed time, never runtime tokens or signed URLs. The Node entry receives the runner-provided same-run identity and invokes Python standard-library code, without installing packages or widening workflow permissions.

The eight-runner ARM host keeps the existing artifact-cache LRU and active-transfer protection. Its service configuration caps retained ZIPs at 32 GiB and reserves 64 GiB of filesystem space for extracted workspaces and two Docker stores. The existing service accepts `--capacity-gib` and `--reserve-gib`; apply changes while transfers are idle. No second cleanup service is added. Existing task cleanup continues to reclaim each group's own containers, inputs and outputs.

## 7. Initial coverage and rollout evidence

This is the single initial coverage ledger for #152. The Chinese guide links here for scope, reasons, evidence and follow-up. Selected cases require actual successful results.

| Architecture / owner | Predeclared scope | Public execution evidence | Gap / next step |
| --- | --- | --- | --- |
| x86_64 / all six owners | Existing complete owner entries, split core/sandboxer/orchestrator; OBS excluded | [Core](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35751885794/job/106831237865), [sandboxer](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35751885794/job/106831237847) and [orchestrator](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35751885794/job/106831239335) passed with prepared assets | Each admitted PR must retain its own plan, results and applicable working-set smoke; initial rollout closure evidence is recorded in [#152](https://github.com/kuasar-sandbox/kuasar-sandbox/issues/152#issuecomment-5786411173) |
| x86_64 / source checks | Required unit/race/vet, pinned-BPF stats, ENOSPC, Collector source regressions, UFFD | [Separate required source job passed all six checks](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35751885794/job/106828635736), including the UFFD source benchmark | Retained for applicable PR owners; PR working-set smoke remains required |
| aarch64 / accelerator | Existing cache/store/rolling/manifest and port-lease non-KVM suite | [Native ARM execution passed](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35751885794/job/106829880307) | Keep the declared non-KVM scope |
| aarch64 / guest-runtime | Existing non-KVM flatten/OCI suite | [Native ARM execution passed](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35751885794/job/106829880307) | Keep the declared non-KVM scope |
| aarch64 / connector, sandboxer, orchestrator, platform | Product identity/composition only; no selected owner E2E | [Composition and provenance passed](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35751885794/job/106829377176); exclusions fixed before execution | No independently selected ARM non-KVM owner entry; VM/KVM/restore/Builder/cluster parity is follow-up |
| both / credentialed OBS or real cloud | Not selected | No cloud claim | Separate environment and evidence required |

[Aggregate run 35751885794, attempt 1](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35751885794) passed both declared profiles and published [release-v0.1.5-preview.20260922.4](https://github.com/kuasar-sandbox/kuasar-sandbox/releases/tag/release-v0.1.5-preview.20260922.4) from source/framework `69c26d2e9d7a494b3463e42c3b8c20ac1119de4f`. Its release validation binding records plan `00969ac8d0bd389b78101ece51675c9315ce2d985beaf6c18b36a8169dcc700b`, independent owner test pins, both provenance digests and successful shard results. All fourteen published assets match the tested staged digests; anonymous SHA256SUMS readback passed. All six component units were reused, and eighteen historical release/tag/asset identities remained unchanged. Standard x86 jobs used `ubuntu-latest`; native ARM used `ubuntu-24.04-arm`.

[PR #129](https://github.com/kuasar-sandbox/kuasar-sandbox/pull/129) activated this shared workflow at `integration-tests.yml` in commit `dea0bc66ae766caf47f3c6684a7f426b79b730ba`. The temporary artifact alias and source orchestration are removed; component wrappers still use `ci-entry.yml@main`. Its [required pre-merge run](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35756663913) passed source E2E, UFFD and working-set smoke using the previous trusted framework. That source qualification remains separate from artifact PR acceptance: each real caller records its resolved framework SHA, baseline/delta plan, prepared-workspace execution, both architecture results and applicable working-set smoke. [#152](https://github.com/kuasar-sandbox/kuasar-sandbox/issues/152#issuecomment-5786411173) records the final caller evidence and closure of the scoped initial acceptance on 2026-09-22; the coverage exclusions above remain unchanged.

Completed Public source acceptance: [platform #159](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35660952525), [accelerator #144](https://github.com/kuasar-sandbox/accelerator/actions/runs/35662919390), [connector #64](https://github.com/kuasar-sandbox/connector/actions/runs/35662687375), [sandboxer #267](https://github.com/kuasar-sandbox/sandboxer/actions/runs/35640791998), [orchestrator #408](https://github.com/kuasar-sandbox/orchestrator/actions/runs/35654577585), and [guest-runtime #74](https://github.com/kuasar-sandbox/guest-runtime/actions/runs/35640824293). These runs exercised the source path during initialization; the table tracks the separate artifact rollout.

Accelerator, connector, sandboxer and orchestrator are Public; visibility and anonymous source/asset access were read back after the authorized cutover. Their actual Public source CI passed before normal merges, alongside platform and guest-runtime. The historical capability disposition is closed in [#82](https://github.com/kuasar-sandbox/kuasar-sandbox/issues/82#issuecomment-5765674410): those fixtures used per-invocation loopback/local-only authority, the original instance was destroyed, and copied fixtures create independent local instances. Ordinary review and required checks remain in force.

## 8. See also

- [Release](release.md): selection, first ARM initialization, assets and publishing.
- [Deployment](deployment.md): runtime services and capabilities.
- [Runner operations](../ci/runner/README.md): existing persistent infrastructure.
- [Test quick start](../test/QUICKSTART.md): developer E2E prerequisites.

Connector Egress uses the `connector-vpp` native product. Its fixed six plugins and C runtime are statically linked into one executable. The component builds directly into `bin/<arch>/`, with `connector-ctl`, `connector-vpp` and `vpp-runtime.json`; component archives and prepared products retain the same layout under `bin/`. License materials are delivered under `share/licenses/connector/native/`. VPP follows the existing `native-deps` tarball, checksum, patch-series and build stages, and its complete native output is restored through the `vpp` component of `native-cache`. The cache also retains static-library build evidence and system license materials, and fingerprints the selected compiler, linker and static libraries. Selected Connector Go or native changes select the matching VPP product on each native architecture. The trusted reader validates the executable and receipt without executing candidate code, rejects ELF interpreters and shared-library dependencies, and requires an empty system-library dependency list; release packaging binds the native input record to selected source files. `network.egress.sh` consumes the prepared directory for local/remote, locator, reload, automatic reclamation and 12288-context/196608-connection acceptance. Node-infra copies the same files directly. The gateway configuration may omit `vpp`: Connector locates `connector-vpp` beside its own executable by default. The existing Docker deployment case exercises that default and the managed service when the selected Connector includes VPP. Historical Connector archives without VPP keep their existing contract.
