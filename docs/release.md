[English](release.md) | [简体中文](release_zh.md)

# Release

This is the maintainer contract for selecting component versions, producing and
publishing aggregate assets, and recovering publication failures. Consumers use
[installation](installation.md); operators changing a deployed system use
[upgrades](upgrading.md). CI admission and execution evidence belong to [CI](ci.md).

## 1. Overview

Kuasar Sandbox separates component publication from platform aggregate publication. A component version describes an independent component delivery; an aggregate version describes a set of already-published components that passed exact-asset validation together. Neither version is derived from the other, and they need not have matching names.

The release units are:

- `accelerator`, `connector`, `sandboxer`, `orchestrator`: `vX.Y.Z`;
- `guest-runtime` runtime: `runtime-vX.Y.Z`;
- `guest-runtime` kernel: `vmlinux-vX.Y.Z`;
- platform aggregate: `release-vX.Y.Z`.

`guest-runtime` has runtime and vmlinux release units but remains one component repository. Every version line accepts the `-preview.YYYYMMDD[.N]` suffix. The optional revision `N` is a positive decimal integer without leading zeros; for example, `preview.20260914.1` is the first explicit revision of that date. Dates and revisions sort numerically, and the next date sorts after every revision of the preceding date. Preview is a GitHub prerelease; Stable is not a prerelease. Published versions are never overwritten, renamed or rebuilt.

## 2. Configuration contract

Each maintained platform branch uses two version-selection manifests:

- `releases/release.yaml`: the next planned Stable aggregate version on that branch;
- `releases/daily-preview.yaml`: the branch's currently maintained Daily Preview version.

This is the release-state contract, not a second version-metadata system or historical directory. Earlier selections remain in each manifest's first-parent Git history. The parser always requires:

```text
daily-preview.yaml/version >= release.yaml/version
```

The comparison uses numeric aggregate `MAJOR.MINOR.PATCH` values, not string ordering. A Stable manifest can select only Stable components. A Preview manifest can mix Stable and Preview components. Both manifests must list exactly six release units with their respective correct tag prefixes.

The two manifests below are examples, not a list of current published versions. New aggregate selections declare `delivery: node-infra-v2`; `node-infra-v1` and `workbench-v1` remain readable for previously selected aggregates. Omitting `delivery` selects the historical reading contract and cannot be used for new aggregate assembly.

### Optional native Sentry

Both manifests accept a pair of top-level fields. Set `sentry_tag` to a published
`sentry-vX.Y.Z` in guest-runtime and `sentry_sha256` to the 64 lowercase hex
digits of its x86_64 archive digest. Omit both to keep the default. The
extension stays on its own Release. Daily preserves an explicit pin and checks
it against the selected Sandboxer and Runtime on every assembly. Upgrading or
removing the pin requires a reviewed manifest change. The aggregate's six
dual-architecture units and asset set stay unchanged.

### 2.1 Stable manifest

`previous_version` is optional for the first Stable release. When present it names an earlier Stable release; release notes never substitute a Preview or the repository's entire history as the first Stable baseline.

```yaml
version: release-v0.5.7
delivery: node-infra-v2
previous_version: release-v0.5.6
components:
  accelerator: v0.1.12
  connector: v0.1.9
  sandboxer: v0.3.5
  orchestrator: v0.4.3
  runtime: runtime-v0.1.2
  vmlinux: vmlinux-v0.1.0
```

`previous_version` must be strictly earlier than `version`. A formal aggregate can select component versions that differ from one another and from the aggregate version.

### 2.2 Daily Preview manifest

```yaml
version: release-v0.5.7
delivery: node-infra-v2
previous_version: release-v0.5.6
preview_version: preview.20260831
previous_preview_version: preview.20260830
components:
  accelerator: v0.1.13-preview.20260831
  connector: v0.1.9
  sandboxer: v0.3.6-preview.20260831
  orchestrator: v0.4.3
  runtime: runtime-v0.1.2
  vmlinux: vmlinux-v0.1.0
```

The complete aggregate tag is `version + "-" + preview_version`. Later Previews on the same aggregate line use `previous_preview_version` as their update baseline. The first Preview on that line uses `previous_version`.

New Stable and Daily manifests select only the six component **tags**. `test_revisions` and independent test/helper/document source overrides are rejected. For each owner, product source, E2E cases, runtime libraries, helpers and guides come from its selected unit tag; guest-runtime uses the runtime tag, while kernel guides use the independently selected vmlinux tag. The aggregate source provides platform tests and guides. The current build checks its selected source inputs; source or historical test records are not published or used to qualify released packages.

Aggregate fetching retrieves each named tag once and verifies its automatically resolved commit before and after retrieval. The source checkout and `source-records.json` are run inputs. The current build checks the selected tags and clean source inputs. Helper packages carry only runtime fields and file integrity information. Source links in component guides use the selected tag. Tests or guides changed only on a newer branch do not enter an aggregate that reuses an older product tag.

New component builds fix their current source, selected dependencies, build order and inputs, then undergo final combination acceptance. Published packages are reused by exact tag without release-body or historical Actions eligibility checks. Current-stage plans, hashes and acceptance results remain temporary pipeline inputs, separate from human release notes. Oversized human notes stop publication for manual editing.

Ordinary test/document changes do not widen product input differences or force a product/kernel version. To deliver such changes, explicitly select a normally published new owner tag. Missing declarations fail explicitly; neither newer HEAD files nor fabricated declarations can fill the gap.

Historical manifests are read from their aggregate tag. Obsolete test/source records are ignored; they do not authorize independent source selection or require old Actions retrieval. Consumers need the exact complete published package set and valid native GitHub asset sizes/digests. Source code is fetched by the corresponding unit tag only when the current operation actually compiles or reads it.

The helper build fetches the complete Python 3.12 Demo wheel closure using the committed version/hash lock. Packaging requires both architectures of local wheels and their package/version/digest manifests; public preparation installs only those wheels without an index.

Advance `previous_preview_version` only after the current aggregate has a complete published Release. When an unpublished selection rolls over to a new date, retain its existing baseline (or keep the field absent for the first Preview). An abandoned selection may contain component tags that were never published and cannot serve as an update baseline.

After Stable `V1` is published, continued development on the same branch must first advance Daily to `V2` and set `previous_version: V1`. Advance the Stable manifest when preparing `V2`. After `V2`, advance both toward `V3`, and so on. When Daily and Stable name the same version and that Stable aggregate has already been published, the line is closed: no new Preview and no repeated Stable publication. If the same-version Stable Release exists but its assets or tag are incomplete, Daily also defers before any manifest or component changes; it does not publish a Preview alongside an incomplete Stable.

### Go dependencies across components

A component that requires another selected Go module declares its Stable tag in `go.mod`. For a Daily dependency selected at `vX.Y.Z-preview.DATE[.N]`, the declaration is `vX.Y.Z`. The selected tag determines this value even when the manifest sets a different future version floor. The rule covers direct and indirect requirements on selected modules. The kernel and tools included as binaries remain release inputs.

Daily aligns mismatched declarations on the corresponding consumer branches through ordinary pull requests before freezing the manifest. The controller uses the actual merge commits to recalculate downstream selections. Preview builds and consumer tests map only the selected prerelease dependencies to their exact checkouts through a temporary Go workspace. Stable builds resolve public dependencies with `GOWORK=off`. The split Sandboxer CLI uses a workspace containing just that CLI and its same-commit SDK, with no replacements for public modules. The aggregate verifies a clean telemetry consumer and a version-qualified `go install` for `node-ctl` after the Stable component tags are available. Published components and recoverable stages keep their existing identities.

For a first Stable publication, `make release` prepares consumers in dependency order. It waits for the selected upstream releases, including the root Go module tag of a modern Runtime, then resolves only the shipped Go CLI dependency graphs for Linux x86_64 and aarch64. It adds the required public checksums and minimal indirect-version changes together before opening `automation/align-go-stable/<source-ref>/<unit-tag>`. This preparation lists dependencies without compiling or running a full `go mod tidy`, and confirms readonly resolution of the SDK and its command. The split CLI uses full CI even for SDK checksum additions. The exact dependency compilation, normal required PR CI, reviews and branch protections still apply; a `go.mod` change does not qualify for the checksum-only lane. The producer receives the actual squash SHA after that PR merges. No sums are invented for unpublished versions. An active producer, an existing tag or Release, or a retained accepted publication stage keeps its original source and dependency selection. Failed attempts without published state or a retained accepted stage do not prevent preparing a corrected source.

Daily uses the existing CI GitHub App to open alignment PRs. Its component writer token is scoped to sandboxer, orchestrator and guest-runtime and needs Contents and Pull requests set to Read and write. The organization owner must approve any increase on the App installation. Daily supplies this identity automatically. Local `make release` can use the current authenticated `gh` user; before starting any components it checks that user's write access to every consumer known to need checksum entries. The dedicated Stable branches, commits and PRs must belong to that account. An existing App setup remains available through `GO_ALIGNMENT_TOKEN` and `GO_ALIGNMENT_BOT`; its access checks use that writer token and do not require the user API unsupported by installation tokens. Already aligned sources need no alignment writer. Authenticate `gh` with the authorized repository account before invoking `make release`; no App private key or new service is required for this user path.

## 3. Branches and version lines

Each platform branch maintains its own Stable and Daily manifests and can reuse complete component Releases by exact tag. The mainline Daily target is 0.5.0, with 0.4.0 as its first baseline. The scheduled scanner runs on `main` only. Manual branch selection remains available.

New Stable and Preview builds for the platform, Accelerator, Sandboxer and Orchestrator on 0.4 use their respective `release/v0.4.x` branches. On 0.3, the platform, Sandboxer and Orchestrator use `release/v0.3.x`. The remaining components on these lines use `main`. The 0.1 and 0.2 lines use their own maintenance branches.

The vmlinux release unit publishes every new kernel from `guest-runtime/main`, including `vmlinux-v0.1.x` versions. A maintenance aggregate pins a complete kernel Release. To select a new kernel in maintenance, publish it from guest-runtime main first, then update the maintenance manifest. Runtime follows the usual component branch rules.

Platform GitHub Latest is updated only by a Stable aggregate published from platform `main`. Each component repository independently manages its own Latest through its serialized publisher, using the version and publication-time rules in [component publication](#6-component-publication-cli). Component maintenance Stable releases and all Previews do not update Latest. Platform aggregates always select components by exact manifest tags, not by component Latest.

Platform and component maintenance branches need not have matching names. Platform `release/v0.5.x` can aggregate `sandboxer release/v0.3.x`, `orchestrator release/v0.4.x` and a fixed vmlinux version released only from `main`.

## 4. Daily branch scanning and component selection

The `Daily Preview Scanner` runs on an Asia/Shanghai schedule. Scheduled runs and manual runs without `platform_ref` scan `main` first, then only the branches in [the maintenance list](../.github/daily-preview-branches.txt) on `main`, in file order. Creating a maintenance branch leaves automatic previews off.

To enable a branch, submit a PR against `main` adding its exact `release/vMAJOR.MINOR.x` name on a separate line. Remove that line to disable it. An empty file selects only `main`. Blank lines are ignored. Duplicate or invalid names, including wildcards, fail before dispatch. A list-only change does not trigger a new aggregate. Preview GC still checks maintenance manifests independently of this list.

For a single run, use `gh workflow run daily-preview.yml --ref main -f platform_ref=release/v0.2.x`. This selects only the requested branch and leaves the schedule unchanged. The normal release checks still apply. If Stable has closed the current Daily target, advance the branch's Daily manifest to the next version first.

The scanner pins each branch HEAD SHA, then loads the trusted controller from platform `main` to process that SHA. The controller accesses component repositories with a read-only contents GitHub App token. The token is passed only through a subprocess-scoped Git HTTP authorization header, never through remote URLs, repository configuration or logs. All branch coordinators and Preview GC share one GitHub Actions concurrency key, preventing manifest selection from overlapping GC planning/dispatch. The scanner dispatches and waits for branches in order. Cancelled or timed-out branch tasks receive at most three attempts in that scan; later scans recover work that remains incomplete. The controller rechecks the live branch immediately before dispatching a new aggregate stage, after component publication. This check does not invalidate an already accepted immutable stage. If a branch moves during selection, manifest commit or before fresh aggregate dispatch, the current run does not overwrite remote state; the next run starts from the new HEAD. A deterministic failure is recorded while other branches continue, and the scanner reports failure at the end. One broken maintenance line therefore cannot indefinitely starve other branches.

### 4.1 Source-branch mapping

- Platform `main` always selects every component repository's `main`.
- A platform maintenance branch derives the component branch from that unit's Daily-manifest version. Both `v0.3.5` and `v0.3.6-preview.*` map to component `release/v0.3.x`.
- Runtime derives its maintenance source branch from `runtime-vX.Y.Z`. On a maintenance branch, the vmlinux selection is fixed even if guest-runtime has a matching maintenance branch.
- If the derived branch is absent, that unit reuses the manifest's complete Release without automatically changing its version. If an upstream dependency changes in the current round and the unit needs rebuilding, the entire selection is deferred. It does not write an aggregate manifest combining the old downstream binary with new dependency versions.

The six units in one platform maintenance branch can therefore come from six different component version lines.

### 4.2 Tag selection

Tag selection does not choose the largest SemVer across all branch history. It walks backward from the selected branch HEAD along first-parent history. The first commit with a complete usable Release tag wins. SemVer selects the largest valid tag only among tags on that same commit. A maintenance branch also ignores tags outside its `MAJOR.MINOR` line.

The Daily manifest's configured tag participates in the same commit-position comparison:

- the commit closer to HEAD wins;
- on the same commit, the largest SemVer wins;
- a configured tag outside the selected branch's first-parent history stops selection, preventing accidental selection of a side branch or historical major version.

A winning tag is reused when the unit’s actual product/package/material inputs have not changed, even when documentation, tests or workflows moved HEAD. The kernel unit retains its existing relevant Makefile projection. If relevant inputs changed after a winning Stable tag, Patch is incremented once to produce `vX.Y.(Z+1)-preview.YYYYMMDD`. If a winning Preview is behind HEAD, its core version is retained and only the date and optional revision change. The next scan sees that Preview and does not repeatedly increment Patch.

The Daily manifest may separately declare `component_next_versions`, a mapping of non-kernel units to stable core versions, such as `accelerator: v0.2.0` or `runtime: runtime-v0.2.0`. These are floors for future Preview publication, not selected tags: unchanged product and dependency inputs still reuse the existing release. Only when the normal rules require a new publication does its candidate use the greater of the normal core and the configured floor, with the scan's date and revision. Daily preserves this mapping when writing back reused components and resuming dependency rebuilds. Maintenance-branch targets must match the unit's derived source branch's major/minor; vmlinux cannot have a target. Partial recovery, collision checks and all normal release gates are unchanged. For a later Stable release, explicitly select the matching stable cores of updated units and retain unchanged Stable units in `release.yaml`; the formal coordinator does not read these Daily targets.

Dependency selection compares the linked/embedded source inputs used by each consumer. An unrelated CLI or documentation change does not rebuild all reverse dependencies. Runtime tracks accelerator flatten libraries and sandbox-init inputs; other Go consumers track their linked libraries. Already published components are reused as finished products by the selected tag and native asset metadata; their historical dependency markers are neither read nor audited. New builds still pin their current dependency inputs and undergo final combination acceptance. These changes do not rebuild vmlinux. If a unit already published a Preview with the requested date and revision and dependencies change again, the process defers. An operator can request a larger revision through the scanner, for example `gh workflow run daily-preview.yml --ref main -f date=20260914.1`. The controller reselects the current source and dependency closure into new tags; it does not replace complete Releases. Repeating the same request resumes it, and scheduled scans resume an unfinished maintained revision until the next Shanghai date. Revisions are explicit, never automatically incremented. Newly published components must match the aggregate’s complete date-and-revision suffix; reused versions retain their original bytes.

A code change on the selected platform branch also creates a new aggregate Preview even if all six components are reused. Version planning and notes in the release manifests, and changes confined to the unshipped release-maintenance guides do not trigger an automatic publication when the selected components and delivery contract are unchanged. A new version line can reuse its explicit complete predecessor as the CI baseline; it does not need a bootstrap Preview. Delivered guides, tests, recipes and unknown paths still require a new aggregate. Existing accepted publications are recovered before reporting no delivery changes. Workflow run names for an aggregate version bind its platform source SHA. While any matching run remains active, the controller leaves the current Daily manifest unchanged, even if a newer run was cancelled or finished. A new branch HEAD gets a new run identity; old inputs are not rerun and an in-flight manifest is not rewritten. A branch-coordination task's identity also includes its requested date, so scans on different dates at the same platform SHA cannot incorrectly reuse each other's results.

If a dependency rebuild was committed to the Daily manifest before its component Release existed, a later scan resumes that pending Preview even when the selected dependencies already equal the manifest. This applies to both Stable and Preview winners; advancing the date or revision publishes the rebuild under the newly selected suffix. Complete Releases are reused by the selected tag, package set and native asset metadata, without auditing historical dependency bindings.

<a id="first-arm-initialization"></a>
### 4.3 First migration to tag-selected inputs

Make the platform source-contract mechanism available before the component producer workflows that use it. Verify that each owner source branch contains its local guide declaration and every required input, then review a **separate** aggregate manifest change selecting normal new owner tags and an aggregate version.

When introducing helper declarations, land the component declarations and recipes under the existing CI framework before enabling declaration discovery in the platform. The platform change can then validate against the original published baseline using the read-only evidence boundary in §8.1. Newly merged declarations do not replace missing declarations in old tags; the separate first tag selection makes them available to new publication.

The first capability-requirement generation must move all six test owners together.
Land its separate new-tag Preview selection under the existing framework while
retaining a complete published predecessor. Validate the platform framework PR
with all five owner declaration PRs as live companions, each with its own current
successful integration check. Merge the framework first, then those owner PRs,
and publish the selected component tags from their merged branches. Complete
capability-aware aggregate exact-assets validation before considering the cutover
finished. Until that aggregate is published, ordinary source requests that combine
new declarations with old selected tags fail explicitly. Neither that temporary
failure nor source CI success authorizes bypassing publication checks, borrowing
branch files for a released tag, or publishing a mixed-generation aggregate.

For Preview, use the normal component release entry points in §6 against that committed selection, in dependency order: accelerator and connector, then sandboxer, then orchestrator and runtime. After the mechanism lands, complete acceptance of a new Preview before the Stable cutover; Stable then uses the formal coordinator's committed selection. Once the selected component releases exist, use the normal aggregate entry point in §7 and all validation gates in §8. The independently selected vmlinux tag may remain unchanged when its relevant kernel inputs are unchanged and its selected documentation is complete.

This explicit first migration is separate from the generic Daily docs-only reuse algorithm; that algorithm cannot substitute for the reviewed new-tag selection. Do not widen product-change inputs or add a forced-build rule. Historical tags and packages remain immutable under the read-only contract in §2.

### First ARM initialization

Mainline initialization is complete. [release-v0.1.5-preview.20260922.4](https://github.com/kuasar-sandbox/kuasar-sandbox/releases/tag/release-v0.1.5-preview.20260922.4) is the first published baseline with successful x86 and declared native ARM non-KVM results, bound to source/framework `69c26d2e9d7a494b3463e42c3b8c20ac1119de4f` by [aggregate run 35751885794](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35751885794). Its fourteen assets preserve the tested bytes. [PR #129](https://github.com/kuasar-sandbox/kuasar-sandbox/pull/129) then activated ordinary artifact PR resolution in `dea0bc66ae766caf47f3c6684a7f426b79b730ba`. Ordinary PR/Daily use does not require another initialization or rerunning that publication; `initialize_arm` remains false by default. See the [CI coverage ledger](ci.md#7-initial-coverage-and-rollout-evidence) for the declared profiles and retained evidence.

The first dual baseline is an explicit operator action after the public-target implementation and authorized component cutovers. Dispatch `daily-preview-branch.yml` with the existing exact `platform_ref`, `platform_sha`, `date` inputs and `initialize_arm=true`. `INITIALIZE_ARM` defaults to false. Choose a legal new Preview date/revision; each historical AMD64-only unit receives a new version, built for both targets from the same exact selected source/dependency tuple. A missing maintenance source branch defers initialization instead of inventing a source version.

The aggregate stage validates the current declared x86 and native ARM non-KVM profiles; ARM KVM parity is not a prerequisite. Once published, normal PR/Daily resolution uses that exact aggregate. No historical tag, asset or SHA256SUMS is modified, and normal runs do not implicitly request initialization or fall back to full source builds. A new Stable selection likewise needs dual unit versions; historical Stable versions remain unchanged.

## 5. Recovering incomplete publication

A complete Release has the exact package set for its selected tag, an appropriate prerelease state and valid native GitHub asset IDs, sizes, digests and upload states. Optional historical SHA256SUMS attachments are ignored. Single-architecture historical releases remain valid; partial architecture sets are incomplete. A `node-infra-v2` aggregate requires all twenty packages; `node-infra-v1` retains eighteen; a historical Workbench aggregate requires fifteen. Missing or ambiguous asset metadata is retained and reported, never treated as authority to delete a supposedly incomplete release.

Only tags with complete Releases are candidates for finished-product reuse. An incomplete publication stays available for recovery:

- Active publication or deletion defers the coordinator. Complete component products are reused without historical Actions queries. Reporting an aggregate as published additionally requires its matching full workflow to succeed, including public-download checks and cleanup. This checks workflow status without reauditing historical jobs or artifacts; active final checks remain pending, and failed final checks require recovery of that original run without rebuilding the release.
- Before changing the channel selection, recover an incomplete maintained aggregate from its original source, including same-day retries after main moves. When a configured component Preview is partial, keep the complete current manifest dependency tuple while recovering it before selecting newer versions.
- A failed publish job can resume only when its actual prerequisite jobs succeeded and every required temporary artifact remains available. This includes both component architecture archives and the original Workbench selection, or aggregate stage, validation and required Workbench results. Recovery works even before a Release or tag was created.
- A newer run cancelled before publishing does not hide an older accepted stage. Multiple possible stages, conflicting sources, missing or expired artifacts are retained and reported; select a fresh Preview explicitly when recovery is unavailable. Recovery never deletes partial bytes to make room for a rebuild.
- A successful publisher waits for Release API convergence even if later cleanup failed. When no accepted stage or published object exists, a failed build can use a new run. Build dispatches, publish resumes and cleanup each have a three-attempt budget within the current coordinator invocation; old run attempts do not exhaust future invocations. More than twenty exact matching recovery runs requires explicit resolution rather than an unbounded scan.

A new date or revision does not attach old tags to new component HEADs. Finish the original partial publication before advancing the channel, or retain it and explicitly choose a fresh identifier. Unreferenced completed component Previews remain subject to the existing canonical GC scope and seven-day rollback window.

Recovery first resumes a retained successful publication stage when the version and bytes agree. Missing assets may be filled; same-name different bytes are never replaced. A published Release can only be confirmed read-only against the original accepted stage. For cleanup, a surviving tagless Release must have a known exact source and pass the same canonical-history check used by planning; GC does not require that old source to remain current branch HEAD. Missing Release and tag is already converged. Confirmed 404 is idempotent; network or permission errors are not absence.

### 5.1 First node-infra registry publication

`ghcr.io/kuasar-sandbox/node-infra` must be publicly readable before an aggregate
can complete publication. A public source repository or source label does not
make a new GHCR package public: [GitHub defaults first publication to private](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry#pushing-container-images).

For an existing package, a package administrator checks its visibility and the
publishing repository's Actions access in the package settings before release.
For a new package, let the normal publisher upload the first validated platform
image; its anonymous read-back will fail while the package is private. Retain
that run's stage and successful validation artifacts. A package administrator
then changes the package visibility to **Public** in its settings and confirms
that `kuasar-sandbox/kuasar-sandbox` has Actions access. Resume only the original
failed publish job using the recovery procedure above. It verifies existing
tag bytes, uploads only missing identities, and anonymously reads the manifests,
configurations, all layers and index again before completing publication. Do not
rebuild the same version, seed an unrelated image, overwrite a tag, or weaken the
anonymous checks to initialize visibility. A package API 404 alone cannot
distinguish absence from insufficient package access.

## 6. Component publication CLI

Daily observes source SHAs automatically. Manual component publication may select an exact historical source SHA; version and dependency selectors remain tags, not commit SHAs. In CLI examples, `OWNER_REPOSITORY`, `SOURCE_REF` and `PLATFORM_REF` denote the owner repository, source branch and aggregate branch.

Component workflows use packaging tools from the main workflow commit fixed by `github.workflow_sha`, independently of the selected product source, but require an allowed source branch and an exact commit from its first-parent history as explicit inputs. The examples define matching repositories and branches for automatic identity lookup and dispatch; automatic Daily supplies the same inputs:

```bash
OWNER_REPOSITORY=kuasar-sandbox/accelerator
SOURCE_REF=release/v0.1.x
PLATFORM_REF=release/v0.5.x
gh workflow run release.yml \
  --repo "$OWNER_REPOSITORY" --ref main \
  -f version=v0.1.13-preview.20260831 \
  -f source_ref="$SOURCE_REF" -f source_sha="$(gh api "repos/$OWNER_REPOSITORY/git/ref/heads/$SOURCE_REF" --jq .object.sha)" \
  -f aggregate_version=release-v0.5.7-preview.20260831 \
  -f aggregate_sha="$(gh api "repos/kuasar-sandbox/kuasar-sandbox/git/ref/heads/$PLATFORM_REF" --jq .object.sha)"

OWNER_REPOSITORY=kuasar-sandbox/sandboxer
SOURCE_REF=release/v0.3.x
PLATFORM_REF=release/v0.5.x
gh workflow run release.yml \
  --repo "$OWNER_REPOSITORY" --ref main \
  -f version=v0.3.6-preview.20260831 \
  -f source_ref="$SOURCE_REF" -f source_sha="$(gh api "repos/$OWNER_REPOSITORY/git/ref/heads/$SOURCE_REF" --jq .object.sha)" \
  -f aggregate_version=release-v0.5.7-preview.20260831 \
  -f aggregate_sha="$(gh api "repos/kuasar-sandbox/kuasar-sandbox/git/ref/heads/$PLATFORM_REF" --jq .object.sha)" \
  -f accelerator_version=v0.1.13-preview.20260831 \
  -f connector_version=v0.1.9
```

Current Runtime sources own `sandbox-init` and receive only `accelerator_version`; Sandboxer receives Accelerator, Connector and Runtime versions, and Orchestrator additionally receives Sandboxer. Historical Runtime sources use the optional `sandboxer_version` to obtain their init, with the corresponding historical Host dependency order. The controller derives this contract from the selected sources. Vmlinux has no internal component-version input. Runtime and vmlinux use their own workflows. Preflight fetches the named `main` or matching `release/vMAJOR.MINOR.x` branch and requires `source_sha` to belong to its first-parent history. Daily still supplies the selected branch HEAD by default; an explicit historical commit selects all product, test, helper, recipe and documentation files from that commit, without filling missing contracts from newer sources. Preflight captures the admitted tip, selected SHA/tree, source branch, unit/version and separate trusted framework/workflow revisions. Freeze consumes this immutable admission instead of fetching the moving branch again; build restores the same inputs for both architectures and the final tag points to that checked commit. A historical commit admitted from `main` remains a mainline release for Latest reconciliation. A Preview is not a universal component-release prerequisite. Already published components are reused by their tags; final combination acceptance checks the selected products together. PR merge-ref admission and aggregate branch-HEAD admission retain their separate strict contracts. Dependency inputs name exact, already-complete public Releases; preflight retrieves their selected tags and freezes the checked source inputs. Each architecture builds in its own native job. Publication validates and assembles both original archives without rebuilding products.

Preview additionally requires that `daily-preview.yaml/version + preview_version` at the platform commit identified by `aggregate_sha` exactly matches the aggregate version, and that `components.<unit>` exactly matches the tag being published. Preflight freezes this manifest binding; after acquiring the publication concurrency lock, publication verifies the frozen evidence and checks live Stable-line closure without refetching a newer branch manifest. These admission inputs remain temporary. Release notes contain human text, and new component archives contain runtime payloads and licenses without independent source/build inventories or checksum assets. Historical markers and SHA256SUMS are ignored when reusing released components.

Workflow names include the source SHA and dependency-version tuple solely to locate the current unfinished publication. A matching accepted stage resumes its publish job; source or dependency conflicts retain the stage and require a fresh selection. Component publication is queued per repository. Only a successful Stable publication admitted from main may update Latest; Preview and maintenance publication do not. Version checks prevent rollback within each unit; guest-runtime runtime/vmlinux maintain independent version lines and use publication times when comparing the repository's shared Latest. There is no separate Latest reconciler.


## 7. Aggregate publication CLI

To converge an aggregate version already committed in the selected branch, the local release entry first handles the required component units and then the aggregate transaction:

```bash
RELEASE_VERSION=$(awk '$1 == "version:" {print $2}' \
  kuasar-sandbox/releases/release.yaml)
PLATFORM_REF=$(git -C kuasar-sandbox branch --show-current)
PLATFORM_SHA=$(git -C kuasar-sandbox rev-parse HEAD)
make -C kuasar-sandbox release RELEASE_VERSION="$RELEASE_VERSION" \
  PLATFORM_REF="$PLATFORM_REF" PLATFORM_SHA="$PLATFORM_SHA"
```


If Stable preparation needs to create a platform manifest commit, supply the existing authorized platform writer token through `PLATFORM_TOKEN` (repository contents write permission). Component workflow access remains separate. Alternatively, run `python3 -B release/prepare_notes.py . release`, review/edit and commit/push the manifest through the normal review flow first; an already prepared same-selection invocation makes no platform write and needs no platform writer token. Never put tokens in the manifest or command transcript.

The aggregate workflow also loads trusted tooling from platform `main`, but version selection, system documentation, platform cases and package content come from the exact HEAD of the selected platform branch. Old release scripts on that target branch are not executed as the controller:

```bash
PLATFORM_REPOSITORY=kuasar-sandbox/kuasar-sandbox
SOURCE_REF=release/v0.5.x
gh workflow run aggregate-release.yml \
  --repo "$PLATFORM_REPOSITORY" --ref main \
  -f version=release-v0.5.7 \
  -f source_ref="$SOURCE_REF" \
  -f source_sha="$(gh api "repos/$PLATFORM_REPOSITORY/git/ref/heads/$SOURCE_REF" --jq .object.sha)"
```

Before formal publication, commit the selected versions in `release.yaml` on the target branch. The manifest PR may name future Stable component tags: its read-only check records them as pending publication, without claiming product acceptance. `make release` prepares Go dependency PRs and publishes missing components in dependency order. Once every selected component is complete, it prepares and persists the full notes using their final source SHAs, then triggers the aggregate from that exact prepared commit. To review the description first, run `release/prepare_notes.py` and commit the edited body before `make release`; the existing same-selection prose is retained. A successful mainline Stable becomes Latest. A maintenance Stable remains a discoverable formal release without displacing mainline Latest. Both Stable and Preview must be directly selected by that HEAD's current manifest. Historical manifests are only for resolving existing Releases and GC; manual dispatch cannot backfill them as new aggregate publications.

The short-lived artifact produced by aggregate prepare is immutable publication evidence for that run. After a build/validation failure, redispatch the same version, source branch and source SHA so a new prepare downloads current component Releases. After a partial new-contract publication failure, recover only that publish job with its successful original prerequisites and retained stage. Never rerun the full old workflow to replace its image bytes. Daily can resume that job automatically; Stable refuses to reselect an already published, active, partial, or differently admitted version, so use its original publisher recovery path. Build/validation retries retain the exact-input budget. Publish-only recovery permits three attempts in the current coordinator invocation and does not let historical attempts permanently block a later recovery.

Local release-tool validation:

```bash
make test-release-tools
make test-ci-tools
```

## 8. Release asset validation

Component packages use independent unit/version/architecture names; runtime and vmlinux remain separate version lines. The `node-infra-v2` contract adds two Docker-compatible archives converted from the same native OCI images, with matching configuration IDs and ordered layer diffIDs, for twenty assets. The `node-infra-v1` contract retains one architecture-neutral platform archive, twelve unchanged component archives, two native Workbench image archives, two native node-infra OCI archives and one common deployment archive: eighteen assets, with no independent `SHA256SUMS`. The prior `workbench-v1` contract retains its original fifteen assets. Historical checksum attachments are ignored. Consumers read the manifest under the selected aggregate tag to obtain the complete required package set; missing packages never select compatibility with another version or current main.

Do not publish generated release-metadata JSON or duplicate GitHub's automatically supplied source archives. Selection YAML remains in the repository, not in Release assets or the platform package. Component archives exclude `docs/` and `test/e2e/`; aggregate assembly collects component documentation and E2E inputs from the selected owner tags into the platform archive (§8.1). Kernel documentation follows the separately selected vmlinux product source.

Component workflows build and test from fixed selected inputs in separate native x86_64 and aarch64 jobs. Aggregate prepare downloads the six manifest-selected Releases by fixed asset IDs and verifies native GitHub size/digest, safe archive entries and cross-package collisions. It builds helpers from the selected tags and creates the platform and Workbench archives. Final package installation, startup, combination, public prepare/run and Workbench acceptance use these staged bytes without rebuilding products or helpers. Native x86 runs its required KVM cases; native ARM runs its declared profile and explicitly reports any hardware exclusions. Aggregate exact-assets acceptance skips duplicate component source unit/race/vet jobs; component/source CI keeps its normal gates. Publish checks the current successful results and original stage bytes, then verifies uploaded names, sizes, digests and states against the accepted plan. Plans and results remain temporary workflow inputs and never enter the Release body or packages.

Workbench preparation uses the same canonical case discovery and external-image request function as public `prepare`. The collector resolves each moving tag once for the staged request and binds raw registry manifest/config evidence to the copied Docker archives. Native builds produce one gzip-compressed Docker image archive per architecture, with the aggregate version and exact source labels. The actual compressed bytes must be **smaller than 2 GiB**; oversized or partial inputs fail before staging/publication. The image contains tools and external inputs, while the six product archives remain separate and byte-identical to upstream.

An additional native workbench gate imports those exact staged bytes and starts with empty private Docker state and no external route. On a native KVM-capable host it executes public offline prepare with the current full ordinary selection for either architecture, then reconnects only the owned bridge for run so the existing Demo guest-Internet-egress assertion remains real. GitHub’s hosted ARM runner has no KVM device: its explicit `artifact-only` workbench result validates the archive, imported image and native release inputs, records planned cases separately, and makes no system/offline execution claim. ARM’s ordinary native build and non-KVM E2E lanes remain required. Full native ARM workbench acceptance uses the published bytes and the same `--all --exclude storage.obs.sh` selection as x86, including orchestrator, builder, telemetry and the static no-libc cgroup probe. The selected Guest kernel must provide actual PMEM/EROFS `dax=always`; architecture and runtime assertions remain intact. The case list follows the exact release files, not a historical count. Older limited workbench acceptance remains valid only for its recorded cases. Private daemon isolation, actual selected KVM/UFFD/TUN/BPF operations, and owned cleanup must pass. Workbench system mode is a trusted administrator environment using Docker privileged access; custom host AppArmor/seccomp policy tools and hardening-only proofs are not deployment or publication prerequisites. Generic system startup reports unavailable hardware without claiming its product tests passed. This toolchain environment does not replace the separate compiler-free runtime gate. New native results declare `native-full`; historical `system` results keep their original selection, and hosted ARM keeps explicit `artifact-only` scope. These records bind the exact framework, test source facts, product hashes, archive/config identities, actual compressed size, compression/import time and observed peak disk usage; system results also include start time and executed-case evidence; disk observations are not quotas.

Publication copies the tested saved images to `ghcr.io/kuasar-sandbox/workbench:<aggregate-version-without-release-prefix>`, verifies both architecture config identities and the multi-architecture index, and anonymously reads back each digest-pinned image into a temporary Docker archive. The archive verifier checks every expanded layer against the config from the tested offline image, including on publication retries. Registry digests, image IDs and offline archive hashes have distinct meanings. Existing same-name tags/assets must match; retries upload missing assets without overwriting tested bytes. Cross-service publication is resumable: the GitHub draft becomes public only after the registry and complete GitHub asset set agree. A conflict fails closed. Original source history and published release bytes are not amended.

Keep publishing scripts in `release/`, shared build and packaging inputs in `release/inputs/`, and release-tool tests in `test/release/`. The `releases/` directory contains only the two channel manifests: Stable uses `releases/release.yaml`, and Daily uses `releases/daily-preview.yaml`. Both selection coordinators prepare and persist the complete human description with the selected versions. Preparation reads the complete commit range from the previous selected tag to each planned source SHA, without waiting for future component tags. It lists commit titles, commit links and repository-qualified PR links from GitHub merge/squash subjects. Direct commits remain visible. Comparisons are source-pinned; identical, rollback and diverged histories are distinguished. Kernel entries are limited to commits touching kernel release inputs, while runtime explicitly describes the shared repository history. Incomplete API inventories fail before writing a partial description. Generated prose puts the channel, comparison baseline, selected versions and merge inventory first, followed by concise download and security guidance. Links replace repeated static product descriptions. The manifests remain the source of editable release prose. Publication does not regenerate the inventory, and human prose is not part of product acceptance.

```yaml
notes:
  mode: auto
  body: |
    # Your complete release description

    Include changes, upgrade instructions and compatibility limits here.
```

Use `mode: auto` for generation on changed selections, or `mode: fixed` to keep the full body verbatim across all future selection changes. Auto retries of the same selection preserve manual edits and formatting. Changing aggregate/component versions, predecessor, or delivery regenerates auto notes. The coordinators compare the before/after non-notes selection fields directly, without storing a generation fingerprint. Fixed mode only warns about recognizable stale titles, component rows or documentation links; it never overwrites or rejects the prose because versions changed.

To review or edit the description, update the channel selection in the uncommitted working tree, then run `python3 -B release/prepare_notes.py . release` (or `daily-preview`). For an unpublished component tag, pass its already selected full SHA with `--source-sha UNIT=SHA` (repeat for each unpublished unit); the coordinators supply these identities automatically. The command compares the working selection with its committed HEAD manifest, retaining existing prose when unchanged and initializing it when absent. If both the selection and auto notes are already edited, it stops rather than overwriting the pending prose: review and commit them together before retrying. Preparation uses read-only GitHub repository access. Edit `notes.body`, optionally change `notes.mode` to `fixed`, and commit it. `--check` checks text availability and syntax without writing; it does not establish source or test provenance. Stable `make release` and the Daily coordinator use the same preparation rules. Their single-file commit transaction requires the exact observed branch head, so concurrent manual edits or unrelated branch movement stop dispatch. A lost commit response also stops dispatch: check the branch and rerun from a fresh checkout; an already committed unchanged selection is retained without a duplicate commit.

Indent body lines by four spaces. Literal `|` and `|-` preserve Markdown, blank lines, trailing spaces and Unicode with their normal final-newline semantics. `body` is the entire human prefix, not a Highlights insertion. Old manifests without `mode` remain readable; preparation migrates legacy `body` and `upgrade_notice` into the full body without discarding the notice. Do not combine an explicit mode with `upgrade_notice`. An absent mode does not make prose ineligible for publication.

Publication reads the newest committed channel description for the requested aggregate version. If the channel has advanced, it searches that manifest's first-parent history, not the new version's text; maintenance selections absent from publisher history can use their own manifest. A newer description needs no source SHA, plan ID, correction marker, matching component table or acceptance result. Historical `notes.aggregate_sha` and `notes.selection_sha256` fields are ignored and removed when a manifest is prepared. Human prose is not compared with tested source or staged text. The original plan, product sources, assets, architecture tests and Workbench results remain independently verified. Recover a retained validated stage through its original publisher rather than selecting or rebuilding replacement products. Historical Release bodies are ignored by package consumers.

Selection updates the manifest without applying a length limit. Immediately before publication, the 125,000-character budget applies only to the complete human description. Over-budget prose stops publication and reports its actual size and budget. Edit and commit the manifest manually, then resume the original publisher while the successful stage and unchanged bytes remain available. The publisher only reads the manifest; it cannot compact, truncate or write back prose. Release bodies contain no machine validation, dependency, source or registry records. An expired or conflicting stage fails explicitly and requires fresh acceptance; no permanent recovery evidence store is created.

Consumers extract only the selected product architecture plus `platform-release`; `workbench-<arch>-v*.tar.gz` is imported with `docker load`, never unpacked into that directory. [Installation](installation.md) checks the declared set and selects explicit asset categories. Workbench is optional for users downloading products, but both image assets are mandatory for a new aggregate publication.

Preview, maintenance Stable and mainline Stable use identical asset contracts and release asset validation gates. They differ only in release state and Latest policy.

### Independent published-download checks

`Published Download Check` is a separate, read-only workflow for an exact
already-published version. Its default `bundled` mode executes the unchanged
guide inside the published platform archive. The explicit `current-checkout`
mode uses the reviewed online installation guide from that workflow's exact
checkout commit, requires its full 40-character SHA to equal HEAD, and rejects
staged or working-tree guide changes. It reads the guide with `git show` and
never falls back between sources. The manifest, product selection, platform
archive and every image still come from the requested aggregate version.

After the correction has passed normal review and merged, request both native
architecture checks explicitly:

~~~bash
gh workflow run published-download-check.yml \
  --repo kuasar-sandbox/kuasar-sandbox --ref main \
  -f version=release-v0.1.13 -f guide_source=current-checkout
~~~

The run records its guide mode and exact commit. It retains the complete asset
set, native subset, digest, safe-installation, helper, Workbench/GHCR and node-infra
checks. This is supplementary evidence for the revised online guide and the
unchanged published bytes. It neither changes the original aggregate run's
failure nor repairs the guide inside the old package. Do not rebuild or replace
that version to make the original check pass.

Human errata follow the existing editable-notes contract above: review and commit
the target version's `notes.body` before syncing its exact text. Export and
check the committed description, then update only the public human body:

~~~bash
python3 -B release/release_notes.py export . release-v0.1.13 /tmp/release-v0.1.13-notes.md
python3 -B release/publication_body.py /tmp/release-v0.1.13-notes.md
gh release edit release-v0.1.13 --repo kuasar-sandbox/kuasar-sandbox \
  --notes-file /tmp/release-v0.1.13-notes.md
~~~

Read back the exact body and unchanged release/tag/asset identities. Explain the
bundled-guide defect and link the reviewed correction and separate check without
claiming that the original run passed. Human prose remains separate from product
acceptance; no machine validation records belong in that body. This notes-only
operation does not resume the publisher or change any publication or PR gate.

<a id="documentation-in-the-platform-package"></a>
### 8.1 Documentation payload and source mapping

The platform archive uses repository-local input discovery in
`test/e2e/package_inputs.py`. Component inputs come from the selected owner/unit
tags; kernel guidance comes from the separately selected vmlinux tag. The
assembler discovers canonical cases and runtime libraries by directory convention,
and guides through each selected repository's guide declaration. It also includes
Demo scripts and locks, prebuilt helpers, local wheels, and thin workbench host
entrypoints. It does not copy the whole test tree or include undeclared guides.
`test/e2e/assemble_docs.py` rebases links in whole selected documents without
editing sections, executable examples, configuration values or product binaries.

Platform helpers use `release/inputs/helper-inputs.yaml` and tool pins in `release/inputs/helper-tools.yaml`. Components and older tags can use `release/helper-inputs.json`. Platform helper and guide declarations use JSON-compatible YAML. Schema `1` declares the complete `helpers` inventory (`name`, optional `env`, and case filename patterns in `cases`), the repository-relative `recipe`, and dependency owners in `dependencies`. An owner with no helpers declares an empty list and a null recipe. The generic builder invokes `bash <recipe> <architecture> <output-directory>` in the owner's root with the fixed dependency workspace; internal commands remain in that repository. Every declared output must be a regular, safe executable with the requested ELF architecture. Undeclared, missing or duplicate outputs fail.

The current build plan pins the selected source, declaration and recipe inputs. These temporary checks stay in the current pipeline. New packages contain only each architecture’s `helpers.json` with schema `2`: helper name, owner, environment binding, applicable cases, file size, SHA-256 and permissions. Both architecture inventories must agree, and all declared helpers are delivered; the legacy alias map never limits their number. No source/tree, test revisions, recipe/blob, original plan or producer receipt is packaged.

Public prepare/run validate the actual helper files, ELF architecture, safe paths and permissions, and runtime fields. Old packages are read by projecting their runtime fields without querying historical Actions or preserving source proofs in the prepared workspace. Source builds require the selected owner declaration and complete local inputs; missing declarations fail instead of borrowing a newer source or historical acceptance.

#### Owner runtime input discovery

Each E2E owner maintains its runtime dependencies under `test/e2e/lib/` (the
platform-owned suite uses `test/e2e/platform/lib/`). Assembly discovers all regular
files recursively at the selected owner tag and preserves their paths under
`test/e2e/lib/<owner>/`. Adding a library, data fixture or nested dependency needs
no filename change in another repository. Canonical cases remain discovered from
`test/e2e/cases/*.sh`.

Names beginning with `test_`, Python cache directories (`__pycache__`,
`.pytest_cache`) and compiled Python cache files (`*.pyc`, `*.pyo`) are source-only
by convention and must not be runtime dependencies. Assembly rejects symlinks,
non-regular inputs, missing/empty runtime libraries and duplicate case IDs; it
does not recover omitted inputs by downloading them at execution time. Archive
validation and execution still validate the actual delivered package.

#### Repository-owned documentation selection

The admitted platform source declares guide paths as a string array in `release/inputs/guide-inputs.yaml`. Components and older tags can supply their newline-delimited `release/guide-inputs.txt`. Entries are repository-relative Markdown files,
directories (recursive Markdown discovery), or glob patterns. In the legacy text format, blank lines and
`#` comments are ignored. Every entry must match; missing/empty declarations,
path escapes, symlinks, non-Markdown explicit inputs and overlapping entries fail
assembly. Directory discovery preserves nested paths below `docs/`.

The platform maintains only its own declaration. Components maintain their own
user/developer audience boundary; the aggregator has no per-owner filename list.
Legal material continues to use the existing LICENSE/NOTICE/COPYING conventions.
An independently versioned unit uses `docs/<unit>.md` and its optional `_zh.md`
peer from the unit's exact selected tag, including immutable older tags.

<a id="resource-pool-availability"></a>
#### Resource-pool version availability

Resource-pool configuration and capacity-aware recovery were introduced by
[Orchestrator #515](https://github.com/kuasar-sandbox/orchestrator/pull/515), commit
`766732d787db79ecb18882e4157bc01b8404168d`. The reviewed Stable selection
`v0.1.12` and Daily selection `v0.1.13-preview.20261106` do not contain that
change or its resource-pool contract. Do not copy the newer `resource_pool`
configuration into those versions. Use a component release containing the
feature before enabling it, and follow the complete guide at the selected
component version. A documentation move does not add runtime capabilities.

Navigation uses the selected `node-resource.md#resource-pools` contract when
present, or the selected older `resource-pools.md` contract when present. If
neither exists, it leads to this version notice instead of presenting an older
capacity-budget section as the new feature's contract.

#### Versioned navigation migrations

An owner may declare a small, explicit `release/guide-migrations.json` in its
selected source to keep independently versioned documentation navigable after a
reorganization. This is assembly metadata, not another reader-facing guide or a
set of permanent old Markdown pages. Older tags without it remain valid.

```json
{
  "schema": 1,
  "redirects": [
    {"from": "docs/kuasar-sandbox.md", "to": "docs/architecture.md"}
  ]
}
```

Each `from`/`to` is a repository-relative Markdown path with an optional fragment.
`to_owner` is optional and defaults to the declaring owner; a cross-owner target
must be among the selected source inputs. The assembler reads declarations only
from those exact inputs. It rejects unsafe paths, symlinks, unknown fields,
duplicate sources, cycles and invalid declared targets.

Resolution uses the document actually selected for the output, including an
independent VMLinux source. An existing valid target/fragment wins. Otherwise an
explicit migration can move the path/fragment; a unique heading match after
removing a section-number prefix can resolve old/new heading spelling while
preserving the selected document's real anchor. Ambiguous or unresolved fragments
for a selected target or matched migration fail assembly. A path-only migration
does not discard an unknown fragment or redirect it to a README. Explicit URLs to
historical revisions remain unchanged; the selected original prose, examples and
legal contents are not replaced with current text.

Schema `2` retains `redirects` and adds a `fallbacks` array for evidenced
cross-version references. Each fallback has `from_owner`, `from`, `to`, and an
optional `to_owner` (defaulting to `from_owner`). An original valid reference
always wins, followed by a selected-owner redirect whose resulting fragment is
valid. A redirect and
fallback may share a source only when they name the identical destination; a
different destination is rejected. If neither applies, an explicit fallback chain must reach an
existing document and fragment in the selected source trees. A target outside
the declared package guides stays a source URL pinned to that owner's selected
revision; it is not copied from a newer checkout or manufactured in the package.
Cycles, missing chain endpoints, and unknown or ambiguous fragments fail. A
page-level fallback carries the requested fragment instead of silently replacing
it with the fallback page's own fragment.

These declarations preserve specific reviewed source combinations, not every
historical version combination. For example, image-format preparation moved
from Guest Runtime's `docs/flatten.md` to Accelerator's
`docs/image-preparation.md`. A selected new Accelerator supplies its actual
contract even with an older Guest Runtime. Selecting an old Accelerator together
with a new Guest Runtime that no longer carries the old contract can leave both
locations absent; assembly then fails with the missing endpoint. Select versions
that retain the contract rather than redirecting that reference to a README.

Keep migrations limited to evidenced navigation compatibility. Update and test
them with the owner document move, including current sources, a separately
selected historical kernel, both languages and English-only older inputs.

#### Layout

| Source | Archive destination |
| --- | --- |
| Project README | `guide/README*.md` |
| Project documentation index (`docs/README*.md`) | `guide/index*.md` |
| Selected platform concepts, architecture, user and operator guides | `guide/<topic>*.md` |
| Component README and explicitly selected user contracts | `guide/<component>/<name>*.md` |
| Independently selected kernel guide | `guide/vmlinux/vmlinux*.md` |
| Project test README, QUICKSTART and Demo guide | Their existing `test/` paths |
| Accelerator and guest-runtime E2E README pairs | `test/e2e/<component>/README*.md` |
| Workbench instructions, launcher and its policies/attribution | `workbench/` |
| Project/component license, NOTICE and LICENSES material | `guide/licenses/<owner>/<original-path>` |

Owners select whole capability documents, including the reference and design
sections needed to understand their runtime contracts. Platform input selection
includes the documentation index, complete instance/template tasks, deployment,
security, operations, upgrades and performance. Root README and the documentation
index have distinct archive paths. Both maintained language editions travel
together; complete English-only documents remain valid. The maintained E2E guide
pairs remain beside the canonical flat case set.

Contributor workflows, unselected examples, CI/release maintenance, source tests
and experimental tools remain in their source repositories. Selection belongs to
each owner's declaration, not a duplicated filename list here. Links to omitted
materials use the selected source reference;
following a link does not pull an excluded document into the package. Source
files are not deleted. Selected inputs must exist and be regular files; symbolic
links and destination collisions fail assembly. License and attribution texts
retain their contents; maintained Markdown license-scope navigation is rebased.
Helpers and wheels retain their existing manifests, identities and validation.
No component binaries are repackaged into the platform archive.

#### Navigation and source versions

Links to included documents, images and license files are rebased to their actual
archive paths. Reciprocal language selectors follow the component
READMEs in their new directories. Links to source files that are not included in the archive use GitHub
URLs for the corresponding source reference. Fenced code and inline-code
examples remain unchanged. Ordinary inline links, reference definitions and
HTML `href`/`src` attributes are handled; complex Markdown still requires review.

Directory links without a fragment use the source page's language when a
matching README is included, including component `docs/` links that fall back
to the component README. English is the fallback when no Chinese edition exists.
Direct file links and directory links with explicit fragments keep their named
file or default README target, preserving the original anchor contract.

The release packager obtains exact component references from the selected
manifest's `components` tags and uses the aggregate version for project source URLs.
Documentation and cases therefore refer to the same selected tag; delivering
updated invocation guidance requires explicitly selecting a normal new owner tag. These documentation references
do not change product versions or archive bytes. For direct source assembly, Git
HEAD is used when available, otherwise source links use `main`. A local acceptance run can provide a tab-separated
`DOCS_SOURCE_REFS` file containing owner and exact source revision. This is
assembly metadata, not a runtime configuration option.

The runtime and vmlinux units can select different guest-runtime commits. The
release packager therefore supplies `DOCS_VMLINUX_SOURCE` independently and takes
both `vmlinux.md` and `vmlinux_zh.md` from that selected kernel source. If an older
selected kernel has no Chinese counterpart, assembly does not substitute a
Chinese document from the separately selected runtime source.

Recognized cross-repository `main` links to included documents resolve within the
assembled set. Absolute GitHub `main` links to other files or directories that
exist in the selected source use that source's selected reference, just like
relative source links; queries and fragments are preserved. If an absolute
`main` URL names a file absent from the selected source, it remains unchanged and
requires separate review. Explicit historical-version URLs remain historical references.
External links, including component source URLs, still require the
separate link checks described by [the review policy](../CONTRIBUTING.md#documentation-contributions).

#### Validation

```sh
python3 test/release/test_documentation_package.py
make test-release-tools
```

The focused tests exercise language selectors, native-build links, source URLs,
unchanged executable content, cross-repository links, collisions, symbolic links
and independent kernel-language selection. The release tests also unpack the
actual platform tarball and check that component guidance and source links use
the selected owner tags while both kernel documents come from the selected vmlinux
source, even when those snapshots differ. Final acceptance must additionally run
assembly on the actual reviewed source set, inspect the extracted archive, and validate all
relative paths and heading fragments. Translation completeness is a separate
semantic review; a passing package check is not evidence that pending documents
have been translated.

Within one publication run, Workbench delivery checks and product E2E share
one exact staged image and product/test input identity. The delivery task checks
offline preparation, private daemons, isolation, lifecycle and cleanup; successful
product results supply runtime coverage without a second product run. Hosted ARM
keeps its explicit artifact-only delivery contract.

New workflows do not schedule Workbench A/B groups. Historical grouped results
retain their original stage, job/attempt and producer checks; a newer failed or
rerun producer invalidates older evidence. These are temporary run records,
never Release-body data or a qualification protocol for published-package
consumers. See the [CI contract](ci.md#product-e2e-and-workbench-delivery-contracts).
Release notes have no registry reservation, and normal package consumption is
independent of historical execution records.

## 9. Preview GC

Workbench GC protects actual non-target registry tags and multiarch references, including retained tagless indexes. It deletes only an identified target Preview index and its unshared images, removing the index first. Each deletion rechecks references; confirmed 404 is idempotent, while network/permission failures stop. Unknown orphan ownership is retained for inspection. Release bodies are not consulted, and this does not expand the existing GC candidate scope or retention window.

After a Stable aggregate is published, its version line enters a seven-day rollback window. `Preview GC` generates an exact allowlist from first-parent `daily-preview.yaml` history reachable from the Stable tag, not from broad version globs. It also protects:

- component Previews referenced by retained aggregate tags, including tags without a Release and drafts;
- component Previews referenced by current Daily manifests on `main` or any platform maintenance branch;
- objects with active publication or deletion workflows.

Planning validates the Stable Release, tag, exact historical or dual asset digests, canonical manifest, Preview ownership, Release ID, recoverable source SHA and active runs, producing a temporary, stably ordered plan and digest. Package counts ignore obsolete checksum attachments. A current Daily manifest whose same-version Stable has closed the line no longer protects those Previews. References from other open branches and retained aggregate Previews remain protected. Owning-repository deletion wrappers converge both complete and incomplete canonical Previews. Any pagination, field, reference or ownership inconsistency stops with zero deletions. Manual dry runs are not restricted by the seven-day window, but apply cannot bypass it.

Before dispatching any component deletion, apply re-reads current Daily manifests on every platform branch. A reference added since planning stops the run with zero deletions. The same supported concurrency key also serializes all platform branch coordinators and GC. After GC dispatches deletion, Daily checks every matching component/aggregate publication and deletion run before committing a new manifest. Any active run keeps the manifest unchanged. Global serialization and checks on both sides prevent manifest selection from crossing asynchronous deletion.

Historical aggregate Previews were published before the contract requiring tags to point directly to manifest commits was established and fully enforced. Only for those historical objects, GC uses first-parent manifest history reachable from a Stable tag to prove ownership and exact component selection. Release `target_commitish` must agree with the tag. If the tag commit already has a Daily manifest, it must select that exact Preview and the canonical manifest commit must lie in its first-parent history. An earlier commit without a selection manifest must instead be a first-parent ancestor of the canonical commit. Side branches, tags pointing to other manifests and moved tags without provable relationships are rejected. Current publication, incomplete recovery and all new Previews retain the strict contract that tag commit and manifest commit are identical.

Apply first dispatches the five component repositories' local deletion wrappers. Each uses only its own short-lived `GITHUB_TOKEN contents:write`, verifies the exact Preview tag and source SHA again, then deletes the Release, all assets and tag together. Platform deletes aggregate Previews only after all component candidates disappear. Partial failure does not recreate deleted objects. Component and aggregate deletion have at most three fresh main-workflow dispatches per current GC invocation; historical failed attempts do not lock later runs. Each invocation recomputes canonical history and current references. If a same-name object remains visible or is recreated after successful cleanup, the next apply dispatches a fresh cleanup run. Stable Releases, Stable tags, Actions artifacts and noncanonical orphans are outside the GC deletion set.

An apply run waits for asynchronous deletion and rebuilds the plan from live Releases, tags and protected references every 30 seconds, with planning time added to that interval. It continues through all eligible Stable versions and reports convergence only after each plan has no remaining candidates. The controller has a shared one-hour convergence budget for the run; pending candidates at the deadline cause failure, and a later run resumes from actual repository state. The workflow allows 75 minutes for setup and finalization. A dry run prints one plan per requested or discovered Stable version without dispatching or waiting.

```bash
# Read-only plan against actual release state.
gh workflow run preview-gc.yml --repo kuasar-sandbox/kuasar-sandbox --ref main \
  -f stable_version=release-v0.5.7 -f dry_run=true

# Converge after the seven-day window.
gh workflow run preview-gc.yml --repo kuasar-sandbox/kuasar-sandbox --ref main \
  -f stable_version=release-v0.5.7 -f dry_run=false
```

Workbench Preview cleanup follows the same canonical version/source ownership checks. Before deleting an owned package version, it verifies repository association, immutable digest and source/version labels, and protects active publications, actual non-target tags and children referenced by retained indexes, including tagless indexes. Target index children are considered only within that index’s observed closure; unrelated or ambiguously owned image versions are retained.

## 10. Permissions and reliability

- Cross-repository GitHub App access is limited to `Contents: read`, `Pull requests: read` and `Actions: write`. Each short-lived token requests only the subset required for its current step.
- Daily manifest commits use the same App's separate short-lived `Contents: write` token scoped only to the `kuasar-sandbox` repository. It has no component-repository write access and does not reuse the generic `github-actions` identity.
- Component publication, component deletion, aggregate publication and platform deletion use only their respective workflow's short-lived repository `GITHUB_TOKEN contents:write`.
- Source-fetch tokens on candidate-executing runners are read-only and revoked before execution. This does not isolate persistent App/runner credentials or shared writable state; see [CI runner slots](../ci/runner/README.md).
- Publication first creates a draft, uploads assets and verifies digests; it becomes public only after every check agrees.
- Publishers never overwrite published tags or differing assets. A retained successful stage resumes publication; an already-public matching release is checked without mutation. Expired or conflicting stages require explicit recovery through the protected entry.
- Branch HEAD, tag commit, manifest blob SHA and release asset validation together pin a publication.
- Even when the rendered Daily manifest needs no write, the coordinator rechecks remote branch HEAD and manifest blob rather than dispatching components from a stale checkout.
- New builds pin their selected dependency closure for the current run. Published components are reused by tag without historical binding qualification; final combination acceptance checks the selected products together.
- The scanner has a separate concurrency key. Platform branch coordinators and GC share `preview-manifest-selection-and-gc`. Complete build/publication and deletion workflows share an exact-version mutation group. Cancellation is pending work, not publication success. Successful retained stages resume publication; other safe retries use the current invocation budget described above. Component publish jobs additionally use a repository-wide queue so concurrent versions cannot race Latest. A Stable aggregate admitted from platform main requests Latest; the publisher reads back the Release state and asset identities.


## 11. Protected branches

The required `ci / finalize` check must pass for the current admitted source set. Same-repository platform PRs obtain it from the read-only reusable-workflow finalizer; component and fork callers retain their trusted admission/status finalization. See the [CI acceptance contract](ci.md#1-public-caller-and-trusted-control).

Every check selected by the admitted lane must succeed. The ordinary x86/ARM product E2E jobs may be deliberately skipped for the trusted `docs`, `manifest`, `tooling` or `source` lanes only after their qualification and exact evidence pass. Failed, cancelled or unexpectedly skipped required work cannot produce acceptance; successful control jobs on a Draft do not substitute for qualification. Do not substitute a result bridge or an independently supplied success status.

The platform and five component repositories use squash as their only PR merge method. Each repository protects `refs/heads/main` and `refs/heads/release/v*` with a ruleset that requires PRs, squash merges, resolved discussions and strict `ci / finalize` checks. The ruleset blocks force pushes and branch deletion. It does not use default administrator bypass, signed-commit requirements, CODEOWNERS or a merge queue.

The current `required_approving_review_count` is 0. GitHub counts approvals only from writers other than the PR author. Without an independent write reviewer, requiring one approval would prevent maintainers' own PRs from merging under the ruleset. Review still requires complete diff inspection, resolved review threads and exact current-source evidence required by the admitted CI lane.

Before enabling this ruleset, confirm that the `kuasar-sandbox-bms-ci` installation has approved `Contents: write`. It must not be activated without that permission: Daily Preview could not commit its converged manifest and would be blocked by the deliberately exclusive bypass design.

Create each maintenance branch at the exact commit of its published Stable tag. All six repositories disable `required_linear_history` and set `do_not_enforce_on_create: true` for required status checks. This preserves the original commit and its ancestry, including historical merge commits. Subsequent PRs must pass the required checks and contribute one squash commit each.

Daily Preview must commit its converged manifest directly to the protected target branch. The platform ruleset therefore grants `always` bypass only to the `kuasar-sandbox-bms-ci` GitHub App, ID `4283831`. It writes the platform manifest with a repository-scoped short-lived token. The five component rulesets have no bypass actors. Human maintenance, ordinary `github-actions` and all other Apps are absent from the bypass list. CI always revalidates the PR's exact integration commit and target branch; this bypass does not replace the `ci / finalize` gate for PRs. The App name is an existing registration identifier, not a validation method.

## 12. See also

- [ci.md](ci.md): CI revisions, caches and execution modes;
- [deployment.md](deployment.md): deployment and runtime prerequisites;
- [../test/QUICKSTART.md](../test/QUICKSTART.md): complete aggregate-release validation;
- [../release/](../release/): selection, packaging, coordination, recovery and GC implementation.
