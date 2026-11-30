#!/usr/bin/env python3
"""Trusted product selection and composition for the existing integration lanes.

The resolver supplies the immutable plan. Build outputs are untrusted data: they
can replace only planned products and complete, selected test-owner directories.
No command in this module builds or executes an extracted product.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def delivery_module():
    # Shared names keep downloaded historical assets and staged new assets on
    # one contract without making node-infra a separately versioned component.
    import sys
    sys.path.insert(0, str(ROOT / 'release'))
    import selection
    return selection


def node_infra_module():
    delivery_module()
    import node_infra_assets
    return node_infra_assets


def cluster_native_module():
    delivery_module()
    import cluster_native
    return cluster_native


def egress_native_module():
    delivery_module()
    import egress_runtime
    return egress_runtime

ARCHES = ("x86_64", "aarch64")
OWNERS = ("accelerator", "connector", "guest-runtime", "sandboxer", "orchestrator", "platform")
UNITS = ("accelerator", "connector", "sandboxer", "orchestrator", "runtime", "vmlinux")
SUITES = frozenset(("basic", "storage", "image", "network", "sandbox", "snapshot", "orchestrator", "builder", "telemetry"))
PRODUCTS = {
    "manifest-ctl": "accelerator", "store-ctl": "accelerator", "cache-ctl": "accelerator",
    "connector-ctl": "connector", "connector-vpp": "connector", "sandbox-ctl": "sandboxer", "sandbox-init": "runtime",
    "cloud-hypervisor": "sandboxer", "node-ctl": "orchestrator", "cluster-ctl": "orchestrator",
    "node-stub-ctl": "orchestrator", "e2b-key-ctl": "orchestrator",
    "flatten-ctl": "runtime", "mkfs.erofs": "runtime", "sandbox-runtime.bundle": "runtime",
    "vmlinux": "vmlinux",
}
# Legacy archives may carry this tool; it is not required by the Go generator.
OPTIONAL_LEGACY_PRODUCTS = {"mkfs.erofs", "connector-vpp"}
GO_PRODUCTS = set(PRODUCTS) - {"connector-vpp", "cloud-hypervisor", "mkfs.erofs", "sandbox-runtime.bundle", "vmlinux"}
REQUIRED = {
    "connector": {"connector-ctl"},
    "guest-runtime": {"store-ctl", "flatten-ctl"},
    "accelerator": {"manifest-ctl", "store-ctl", "cache-ctl", "flatten-ctl"},
    "sandboxer": set(PRODUCTS) - OPTIONAL_LEGACY_PRODUCTS - {"node-ctl", "cluster-ctl", "node-stub-ctl", "e2b-key-ctl"},
    "orchestrator": set(PRODUCTS) - OPTIONAL_LEGACY_PRODUCTS,
    "platform": set(PRODUCTS) - OPTIONAL_LEGACY_PRODUCTS,
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def identity(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def digest(path):
    with Path(path).open("rb") as data:
        # Host orchestration retains the launcher's Python 3.9+ contract.
        digest = hashlib.sha256()
        for block in iter(lambda: data.read(1024 * 1024), b''):
            digest.update(block)
        return digest.hexdigest()


def relative(value):
    path = PurePosixPath(value)
    require(value and not path.is_absolute() and ".." not in path.parts
            and str(path) == value and "\\" not in value and not any(ord(c) < 32 for c in value),
            f"unsafe artifact path: {value!r}")
    return path


def case_name(value):
    """Validate the public case-ID contract without introducing test metadata."""
    require(isinstance(value, str) and PurePosixPath(value).name == value and value.count(".") >= 2
            and value.endswith(".sh") and ".." not in value,
            f"invalid E2E case filename: {value!r}")
    suite, rest = value.split(".", 1)
    require(suite in SUITES, f"unsupported E2E suite in case filename: {value}")
    require(re.fullmatch(r"[a-z0-9][a-z0-9._-]*\.sh", rest) is not None,
            f"invalid E2E case filename: {value!r}")
    return value


def source_product_unit(name, init_unit):
    require(init_unit in ('runtime', 'sandboxer'), 'invalid selected init source unit')
    return init_unit if name == 'sandbox-init' else PRODUCTS[name]


def planned_product_unit(plan, name):
    return source_product_unit(name, plan.get('init_source_unit', 'runtime'))


def changed_products(changes, *, init_unit='runtime'):
    """Small product closure; source libraries do not imply standalone rebuilds.

    Each caller selects broad suites from its owned case filenames. Linked flatten and embedded init/flatten
    are explicit products; native inputs select only their own native outputs.
    Unchanged sibling CLIs are supplied by the same aggregate baseline.
    """
    products = set()
    for owner, paths in changes.items():
        require(owner in OWNERS, f"unknown candidate owner: {owner}")
        paths = [str(relative(path)) for path in paths if not path.endswith("_test.go")]
        def touches(*prefixes):
            return any(path == prefix or path.startswith(prefix.rstrip("/") + "/")
                       for path in paths for prefix in prefixes)
        go = touches("go.mod", "go.sum", "Makefile", "cmd", "pkg", "internal", "api", "proto")
        if owner == "accelerator":
            if go or touches("deps"):
                products.update(("manifest-ctl", "store-ctl", "cache-ctl"))
            # These are the libraries imported by guest-runtime's flatten CLI.
            if touches("go.mod", "go.sum", "pkg/flatten", "pkg/image", "pkg/manifest",
                       "pkg/remote", "pkg/sparse", "pkg/tailzip", "pkg/tarstream", "pkg/tar",
                       "pkg/cache", "pkg/store", "pkg/readerr", "internal/util"):
                products.add("flatten-ctl")
            # A carrier writer and its readers must use the same library input.
            # Otherwise a new flatten-ctl can emit a format that baseline
            # sandbox/node binaries cannot read, even with unchanged Go APIs.
            if touches("pkg/tarstream"):
                products.update(("sandbox-ctl", "node-ctl"))
        elif owner == "connector":
            if go:
                products.add("connector-ctl")
            if go or touches("egress", "native-deps", "scripts/vpp-runtime.py"):
                products.add("connector-vpp")
        elif owner == "sandboxer":
            if go:
                products.add("sandbox-ctl")
            # Node management reads checkpoint metadata through the sandboxer
            # library while sandbox-ctl creates it. Keep both consumers on the
            # selected library, without selecting different orchestrator code.
            if touches("go.mod", "go.sum", "pkg", "internal"):
                products.add("node-ctl")
            if init_unit == "sandboxer" and touches("go.mod", "go.sum", "Makefile", "cmd/sandbox-init", "internal", "pkg"):
                products.add("sandbox-init")
            if touches("native-deps"):
                products.add("cloud-hypervisor")
        elif owner == "orchestrator":
            if go or touches("app", "config"):
                products.update(name for name, unit in PRODUCTS.items() if unit == "orchestrator")
            if touches("scripts/cluster-native.py", "scripts/cluster-native-lock.json", "scripts/run-cluster-ctl",
                       "scripts/deb_extract.py", "scripts/native-licenses"):
                products.add("cluster-ctl")
        elif owner == "guest-runtime":
            if touches("go.mod", "go.sum", "Makefile", "cmd/flatten-ctl", "internal"):
                products.add("flatten-ctl")
            if init_unit == "runtime" and touches("go.mod", "go.sum", "Makefile", "cmd/sandbox-init", "internal", "pkg/guestabi"):
                products.add("sandbox-init")
            if init_unit == "runtime" and touches("go.mod", "go.sum", "pkg/guestabi"):
                products.update(("sandbox-ctl", "node-ctl"))
            if touches("Makefile", "cmd/runtime-bundle", "runtime", "native-deps/Makefile",
                       "native-deps/deps/common.sh", "native-deps/deps/build-envd.sh"):
                products.add("sandbox-runtime.bundle")
            if touches("native-deps/Makefile", "native-deps/deps/common.sh",
                       "native-deps/deps/build-vmlinux.sh", "native-deps/deps/vmlinux",
                       "native-deps/deps/linux-patches"):
                products.add("vmlinux")
    if products & {"sandbox-init", "flatten-ctl"}:
        products.add("sandbox-runtime.bundle")
    return sorted(products)


DEFAULT_SUITES = {
    "accelerator": {"storage", "image"}, "connector": {"network"},
    "guest-runtime": {"image", "sandbox"},
    "sandboxer": {"basic", "sandbox", "snapshot", "telemetry"},
    "orchestrator": {"basic", "orchestrator", "builder", "telemetry"},
    "platform": set(SUITES),
}


def suite_selection(owners, arch, case_files, *, native_full=False, changes=None, source_pr=False, init_unit='runtime'):
    """Select broad suites from exact source filenames, then apply lane limits."""
    require(arch in ARCHES and set(owners) <= set(OWNERS), "invalid suite selection request")
    require(isinstance(case_files, dict) and set(case_files) == set(OWNERS), "incomplete test case source set")
    all_cases, by_owner = {}, {}
    for owner, names in case_files.items():
        require(isinstance(names, list) and names and names == sorted(set(names)), f"invalid case list for {owner}")
        by_owner[owner] = set(names)
        for name in names:
            case_name(name)
            require(name not in all_cases, f"duplicate E2E case ID: {name}")
            all_cases[name] = owner
    suites = set().union(*(DEFAULT_SUITES[owner] for owner in owners))
    # An owner's cases outside its defaults expand the selected suites too;
    # e.g. sandboxer's image and network cases must retain their CI coverage.
    suites.update(name.split('.')[0] for owner in owners for name in case_files[owner])
    chosen = {name for name in all_cases if name.split('.')[0] in suites}
    # Rebuilding a linked consumer does not change its source owner. Select its
    # affected E2E consumers separately, using the same frozen change set as the
    # product rebuild closure. Documentation/test-only changes add no coverage.
    if changes is not None:
        require(isinstance(changes, dict) and set(changes) <= set(owners),
                'consumer changes differ from candidate owners')
        affected = {owner: changed_products({owner: paths}, init_unit=init_unit) for owner, paths in changes.items()}
        if 'sandbox-init' in affected.get('guest-runtime', []):
            # Moving PID 1 source must retain its existing host/guest coverage,
            # without changing case ownership or the accepted ARM capability set.
            guest_suites = DEFAULT_SUITES['sandboxer'] | {
                name.split('.')[0] for name in case_files['sandboxer']}
            chosen.update(name for name in all_cases if name.split('.')[0] in guest_suites)
        if any('flatten-ctl' in affected.get(owner, []) for owner in ('accelerator', 'guest-runtime')):
            chosen.update(name for name in all_cases if name.startswith('telemetry.'))
        if any('node-ctl' in affected.get(owner, []) for owner in ('sandboxer', 'guest-runtime')):
            chosen.update(name for name in all_cases if name.startswith('orchestrator.resource-'))
        suites.update(name.split('.')[0] for name in chosen)
    exclusions = []
    if source_pr:
        for name in sorted(name for name in chosen if name.startswith('basic.node-infra-')):
            chosen.remove(name)
            exclusions.append({'case': name, 'reason': 'node-infra is qualified with staged aggregate release assets'})
    if 'storage.obs.sh' in chosen:
        chosen.remove('storage.obs.sh')
        exclusions.append({'case': 'storage.obs.sh', 'reason': 'credentialed OBS case requires explicit opt-in'})
    if arch == 'aarch64' and not native_full:
        supported = by_owner['accelerator'] | by_owner['guest-runtime'] | by_owner['connector']
        for name in sorted(chosen - supported):
            exclusions.append({'case': name, 'reason': 'outside the accepted native ARM non-KVM subset'})
        chosen &= supported
    required = set().union(*(REQUIRED[all_cases[name]] for name in chosen))
    if 'network.egress.sh' in chosen:
        required.add('connector-vpp')
    return {'suites': sorted(suites), 'cases': sorted(chosen), 'required_products': sorted(required),
            'exclusions': exclusions}


def plan_suite_selection(plan, arch, *, native_full=False):
    # Older source plans that staged a candidate image retain its original case selection.
    source_pr = plan['mode'] == 'source' and 'node_infra' not in plan
    return suite_selection(plan['owners'], arch, plan['case_files'], native_full=native_full,
                           changes=plan.get('changes'), source_pr=source_pr, init_unit=plan.get('init_source_unit', 'runtime'))


def compatible_suite_selection(observed, current):
    """Keep immutable native-generator evidence valid without changing it.

    Only the retired native prerequisite may differ. Cases, exclusions and all
    other products remain exact; runtime_payloads independently requires and
    matches mkfs for every selected legacy flatten binary.
    """
    if observed == current:
        return True
    if "flatten-ctl" not in current["required_products"]:
        return False
    legacy = dict(current, required_products=sorted(current["required_products"] + ["mkfs.erofs"]))
    return observed == legacy


def shards(selection):
    result = {}
    for case in selection['cases']:
        suite = case.split('.')[0]
        result.setdefault(suite, []).append(case)
    return result or {'static': []}


def helper_contract_module():
    spec = importlib.util.spec_from_file_location('helper_contract', ROOT / 'test/e2e/lib/helper_contract.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def capabilities_module():
    spec = importlib.util.spec_from_file_location('e2e_capabilities', ROOT / 'test/e2e/lib/capabilities.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def plan_shards(plan, arch):
    if plan['schema'] >= 4:
        return {name: group['cases'] for name, group in plan['lanes'][arch]['groups'].items()}
    return shards(plan['lanes'][arch]['selection'])


def planned_helpers(selection, contract=None):
    if contract is not None:
        return {name: row['owner'] for name, row in helper_contract_module().selected(contract, selection['cases']).items()}
    # Historical plan interpretation only. New producers and consumers always
    # pass the expected source-derived contract.
    spec = importlib.util.spec_from_file_location('public_e2e_workspace', ROOT / 'test/e2e/lib/workspace.py')
    workspace = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(workspace)
    return workspace.required_helpers(selection['cases'])


def archive_name(unit, version, arch):
    require(unit in UNITS and arch in ARCHES, "invalid archive unit/architecture")
    prefix = unit + "-" if unit in ("runtime", "vmlinux") else ""
    require(re.fullmatch(re.escape(prefix) + r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-preview\.[0-9]{8}(?:\.[1-9][0-9]*)?)?", version),
            "invalid unit version")
    if unit == "runtime":
        return f"sandbox-runtime-{arch}-{version.removeprefix('runtime-')}.tar.gz"
    if unit == "vmlinux":
        return f"vmlinux-{arch}-{version.removeprefix('vmlinux-')}.tar.gz"
    return f"{unit}-{version}-linux-{arch}.tar.gz"


def check_architecture(path, arch, *, kernel=False):
    require(arch in ARCHES, "invalid target architecture")
    with Path(path).open("rb") as data:
        header = data.read(64)
    if kernel and arch == "aarch64":
        require(len(header) == 64 and header[56:60] == b"ARM\x64", "expected ARM kernel Image")
        size, flags = struct.unpack_from("<QQ", header, 16)
        require(size >= 64 and flags & 1 == 0 and not any(header[32:56]), "invalid ARM Image header")
    else:
        require(len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01", "expected little-endian ELF64")
        require(struct.unpack_from("<H", header, 18)[0] == {"x86_64": 62, "aarch64": 183}[arch],
                f"wrong ELF architecture for {Path(path).name}: expected {arch}")


def tree_files(root):
    result = {}
    require(root.is_dir() and not root.is_symlink(), f"missing artifact directory: {root}")
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink(), f"symlink in artifact: {path}")
        if path.is_dir():
            continue
        require(path.is_file(), f"non-regular artifact: {path}")
        result[str(path.relative_to(root))] = digest(path)
    return result


def tree_modes(root):
    return {name: (root / name).stat().st_mode & 0o7777 for name in tree_files(root)}


def test_overlay_root(owner):
    # Platform helpers/perf scripts live outside test/e2e/platform. Their whole
    # owned tree travels together, excluding the component-owned subtrees.
    return "test/platform" if owner == "platform" else f"test/e2e/{owner}"


def overlay_case_path(owner, name):
    case_name(name)
    return f"e2e/platform/cases/{name}" if owner == "platform" else f"cases/{name}"


def platform_test_path(path):
    relative(path)
    if path.startswith('e2e/'):
        return path == 'e2e/e2e' or path.startswith(('e2e/lib/', 'e2e/platform/'))
    return not path.startswith('scripts/')


def validate_e2e_layout(files, directories=()):
    """Keep runtime inputs flat while retaining non-executable owner guides."""
    guides = {name for name, mode in files.items()
              if len(Path(name).parts) > 1 and Path(name).parts[0] in OWNERS
              and Path(name).suffix == '.md' and not mode & 0o111}
    documentation = guides | {str(parent) for name in guides for parent in Path(name).parents
                              if parent != Path('.')}
    for name in [*files, *directories]:
        require(Path(name).parts[0] in {'cases', 'lib', 'helpers', 'e2e'} or name in documentation,
                f'superseded owner E2E content: {name}')


def normalize_e2e_cases(stage, case_files, *, from_owners):
    """Expose owner cases/libs through the one public prepared-runner layout."""
    root = stage / "test/e2e"
    cases = root / "cases"
    expected = {name: owner for owner, names in case_files.items() for name in names}
    require(len(expected) == sum(map(len, case_files.values())), 'duplicate E2E case ID')
    if not from_owners:
        require(cases.is_dir(), 'release must contain flat product cases')
        entries = list(root.rglob('*'))
        require(all(not path.is_symlink() and (path.is_file() or path.is_dir()) for path in entries),
                'non-regular released E2E content')
        validate_e2e_layout({str(path.relative_to(root)): path.stat().st_mode for path in entries if path.is_file()},
                            (str(path.relative_to(root)) for path in entries if path.is_dir()))
        require(set(tree_files(cases)) == set(expected), 'release case files differ from pinned test sources')
        return expected
    if cases.exists():
        shutil.rmtree(cases)
    cases.mkdir()
    seen = {}
    for owner in OWNERS:
        suite = root / owner
        owner_cases = suite / "cases"
        if owner_cases.is_dir():
            for source in sorted(owner_cases.iterdir()):
                require(source.is_file() and not source.is_symlink(), f"non-file in {owner} E2E cases: {source.name}")
                name = case_name(source.name)
                require(name not in seen, f"duplicate E2E case ID: {name} ({seen.get(name)} and {owner})")
                seen[name] = owner
                shutil.copy2(source, cases / name)
        owner_lib = suite / "lib"
        if owner_lib.is_dir():
            target = root / "lib" / owner
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(owner_lib, target)
        require(seen.keys() & set(case_files[owner]) == set(case_files[owner]), f'missing pinned case files: {owner}')
        shutil.rmtree(suite)
    require(seen == expected, 'assembled case files differ from pinned test sources')
    return seen


def runtime_uses_go_erofs(flatten):
    # Read ELF build metadata with the existing host inspector. Preparing a
    # runtime must not require a Go compiler or execute the selected payload.
    info = subprocess.run(["readelf", "-p", ".go.buildinfo", str(flatten)],
                          capture_output=True, check=False,
                          env=dict(os.environ, LC_ALL="C"))
    # readelf renders tabs and newlines in the section as ^I and literal backslash-n. The
    # section's binary header is outside the records being selected.
    records = info.stdout.decode("utf-8", errors="replace").replace("^I", "\t").split(r"\n")
    return info.returncode == 0 and any(
        len(fields) == 4 and fields[:2] == ["dep", "github.com/kuasar-sandbox/go-erofs"]
        and fields[2].startswith("v") and fields[3].startswith("h1:")
        for fields in (line.split() for line in records))


def runtime_reader_command(workspace, destination):
    command = ["python3", os.environ["KUASAR_RUNTIME_READER"]]
    if runtime_uses_go_erofs(workspace / "bin/flatten-ctl"):
        command.append("--without-mkfs")
    command.extend([str(workspace / "bin/sandbox-runtime.bundle"),
                    os.environ.get("FSCK_EROFS", "fsck.erofs"),
                    os.environ.get("DUMP_EROFS", "dump.erofs"), str(destination)])
    return command


def runtime_payloads(workspace, arch, expected_init=None, expected_envd=None):
    with tempfile.TemporaryDirectory(prefix="runtime-payloads-") as temporary:
        payloads = Path(temporary) / "payloads"
        command = runtime_reader_command(workspace, payloads)
        subprocess.run(command, check=True)
        result = {}
        names = ("init", "envd", "flatten-ctl")
        if "--without-mkfs" not in command:
            names += ("mkfs.erofs",)
        for name in names:
            path = payloads / name
            check_architecture(path, arch)
            result[name] = digest(path)
            if name in ("flatten-ctl", "mkfs.erofs"):
                require(result[name] == digest(workspace / "bin" / name),
                        f"embedded {name} differs from the selected product")
        # Historical runtime and sandboxer units can legitimately have distinct
        # compiler contexts. Preserve the exact baseline embedded bytes unless
        # this plan explicitly replaces the embedded input.
        for name, expected in (("init", expected_init), ("envd", expected_envd)):
            if expected is not None:
                require(result[name] == expected, f"embedded {name} differs from the selected product")
        return result


def unpack(archive, destination, unit, seen, *, baseline_init=False):
    """Extract regular files only, with canonical names and fixed ownership."""
    native = cluster_native_module()
    egress = egress_native_module()
    with tarfile.open(archive, "r:gz") as source:
        members = source.getmembers()
        local = set()
        for member in members:
            name = member.name.removeprefix("./").rstrip("/")
            if name in ("", ".") and member.isdir():
                continue
            relative(name)
            require(name not in local, f"duplicate archive member: {name}")
            local.add(name)
            require((member.isfile() or member.isdir()) and member.uid == member.gid == 0
                    and member.mode & 0o7022 == 0, f"unsafe archive entry: {name}")
            if name == "bin/vmlinux.sha256":
                require(unit == "vmlinux" and member.isfile() and member.mode == 0o644
                        and member.size == 74, "invalid kernel checksum metadata entry")
            if member.isdir():
                continue
            require(name not in seen, f"conflicting archive ownership: {name}")
            if native.attached(name):
                require(unit == "orchestrator", f"{unit} cannot own {name}")
            elif egress.attached(name):
                require(unit == "connector", f"{unit} cannot own {name}")
            elif unit == "platform":
                require(name.startswith(("test/", "docs/", "guide/", "workbench/")), f"platform cannot own {name}")
            elif name.startswith("bin/"):
                require(PRODUCTS.get(name[4:]) == unit or
                        (baseline_init and name == "bin/sandbox-init" and unit in ("sandboxer", "runtime")) or
                        (unit == "vmlinux" and name == "bin/vmlinux.sha256"), f"{unit} cannot own {name}")
            elif name.startswith("share/"):
                require(name.startswith((f"share/licenses/{unit}/", f"share/sources/{unit}/")),
                        f"{unit} cannot own {name}")
            else:
                require((unit == "accelerator" and name.startswith("test/scripts/"))
                        or (unit in ("connector", "orchestrator") and name.startswith(("deploy/", "test/"))),
                        f"undeclared {unit} payload: {name}")
            seen[name] = unit
        if "bin/vmlinux.sha256" in local:
            require("bin/vmlinux" in local, "kernel checksum requires its kernel in the same archive")
        native.validate_archive(source, members, unit)
        egress.validate_archive(source, members, unit)
        for member in members:
            name = member.name.removeprefix("./").rstrip("/")
            if not member.isfile():
                continue
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as data, target.open("xb") as output:
                shutil.copyfileobj(data, output)
            target.chmod(member.mode & 0o777)


def unpack_baseline(assets, destination, selected, asset_records):
    """Read exact selected release assets, retaining their actual ownership.

    Only this verified baseline path accepts either historical init location.
    New producers and candidate products still use the current PRODUCTS map.
    """
    records = {record["name"]: record for record in asset_records}
    require(len(records) == len(asset_records) and set(selected) <= set(records),
            "baseline lacks unique selected asset records")
    # Check every selected archive before extracting any of them. Never infer
    # a release source from a member's contents or fall back to another asset.
    for name in selected:
        path = assets / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size == records[name]["size"]
                and "sha256:" + digest(path) == records[name]["digest"], f"baseline asset digest mismatch: {name}")
    ownership = {}
    for name, unit in selected.items():
        unpack(assets / name, destination, unit, ownership, baseline_init=True)
    require("bin/sandbox-init" in ownership, "baseline is missing bin/sandbox-init")
    return ownership


def validate_test_revisions(records):
    require(isinstance(records, dict) and set(records) == set(OWNERS), "missing or unexpected owner test pins")
    for owner, record in records.items():
        repository = "kuasar-sandbox/" + ("kuasar-sandbox" if owner == "platform" else owner)
        require(isinstance(record, dict) and set(record) == {"repository", "sha", "role"}
                and record["repository"] == repository
                and isinstance(record["sha"], str) and re.fullmatch(r"[0-9a-f]{40}", record["sha"])
                and record["role"] in ("release", "baseline", "candidate", "companion"), "invalid owner test pin")
    return records


def release_test_revisions(pins, platform_sha):
    require(isinstance(pins, dict) and set(pins) == set(OWNERS) - {"platform"}, "missing release owner test pins")
    records = {owner: {"repository": "kuasar-sandbox/" + ("kuasar-sandbox" if owner == "platform" else owner),
                       "sha": platform_sha if owner == "platform" else pins[owner], "role": "release"}
               for owner in OWNERS}
    return validate_test_revisions(records)


def check_plan(plan):
    if 'source_stages' in plan:
        import source_stages
        source_stages.contract(plan)
    if 'source_scope' in plan:
        import source_lane
        source_lane.validate_plan_scope(plan)
    require(plan["schema"] in (2, 3, 4), "unsupported integration plan")
    require(plan["schema"] < 3 or "helper_contract" in plan, "new plan lacks its helper contract")
    if plan['schema'] >= 4:
        import capability_routing
        capability_routing.validate(plan)
    require(re.fullmatch(r"[0-9a-f]{40}", plan["framework_sha"]), "missing exact framework revision")
    require(set(plan["lanes"]) == set(ARCHES), "plan must contain both architectures")
    contract = plan['baseline'].get('delivery', 'historical')
    delivery = delivery_module()
    require(contract in ('historical', *delivery.MODERN_DELIVERIES), 'unsupported aggregate delivery contract')
    if contract in delivery.MODERN_DELIVERIES:
        baseline = plan['baseline']
        expected = {'platform-' + baseline['version'] + '.tar.gz'}
        expected.update(archive_name(unit, record['version'], arch)
                        for unit, record in baseline['units'].items() for arch in ARCHES)
        expected.update(delivery.delivery_assets(baseline['version'], contract))
        names = [record['name'] for record in baseline['assets'] if record['name'] != 'SHA256SUMS']
        require(set(names) == expected and len(names) == len(expected), 'new aggregate lacks its complete declared assets')
    if 'node_infra' in plan:
        node = plan['node_infra']
        require(plan['mode'] == 'source' and set(node) == {'version', 'source_revision', 'components'}
                and node['version'] == plan['baseline']['version']
                and node['source_revision'] == plan['sources']['platform']['sha'],
                'candidate node-infra source/version differs from plan')
        node_infra_module().validate_components(node['components'])
        for unit, record in node['components'].items():
            owner = 'guest-runtime' if unit in ('runtime', 'vmlinux') else unit
            require(record['sha'] == (plan['kernel_sha'] if unit == 'vmlinux' else plan['sources'][owner]['sha']),
                    'candidate node-infra component source differs from plan')
    case_files = plan["case_files"]
    require(set(plan["test_overlays"]) == (set(OWNERS) if plan["mode"] == "source" else set()),
            "test overlays differ from the exact input mode")
    for owner, names in case_files.items():
        require(owner in OWNERS and isinstance(names, list) and names and names == sorted(set(names)),
                f"invalid candidate case list for {owner}")
        for name in names:
            case_name(name)
    for arch, lane in plan["lanes"].items():
        require(lane["products"] == sorted(set(lane["products"])) and set(lane["products"]) <= set(PRODUCTS),
                "invalid affected product set")
        require(lane.get("embedded_products", []) in ([], ["envd"]), "unknown embedded product")
        if plan['schema'] < 4:
            require(compatible_suite_selection(lane["selection"], plan_suite_selection(plan, arch)),
                    "suite selection differs from trusted source filenames")
        expected_perf = ["working-set-smoke"] if plan["mode"] == "source" and arch == "x86_64" and set(plan["owners"]) & {"platform", "sandboxer"} else []
        require(lane["performance"] == expected_perf, "performance checks differ from trusted mode/owner selection")
    validate_test_revisions(plan.get("test_revisions"))
    if 'source_records' in plan:
        # Facts are derived from selected inputs, never an alternate selector.
        from source_inputs import tag_sources
        records = plan['source_records']
        tag_sources.validate_records(records)
        if plan['mode'] == 'exact-assets':
            for unit, record in records.items():
                selected = plan['baseline']['units'][unit]
                require((record['repository'], record['tag'], record['sha']) ==
                        (selected['repository'], selected['version'], selected['sha']),
                        'source records differ from selected release units')
            require(plan['test_revisions'] == release_test_revisions(
                tag_sources.owner_revisions(records), plan['baseline']['sha']),
                'test source facts differ from selected owner tags')
            platform = plan.get('platform_source', {})
            require(set(platform) == {'repository', 'sha', 'tree'} and
                    platform['repository'] == 'kuasar-sandbox/kuasar-sandbox' and
                    platform['sha'] == plan['baseline']['sha'] and
                    re.fullmatch(r'[0-9a-f]{40}', platform['tree']), 'invalid admitted platform source facts')
    if 'helper_contract' in plan:
        helper_contract_module().validate(plan['helper_contract'])
        for owner, row in plan['helper_contract']['owners'].items():
            source = row['source']
            require((source['repository'], source['sha']) ==
                    (plan['test_revisions'][owner]['repository'], plan['test_revisions'][owner]['sha']),
                    'helper source differs from selected test owner')
            require(any(all(record.get(key) == value for key, value in source.items())
                        for record in plan.get('run_inputs', {}).values()),
                    'helper source/tag/tree not admitted in fixed inputs')
        for lane in plan['lanes'].values():
            planned_helpers(lane['selection'], plan['helper_contract'])
    return identity(plan)


def stage_snapshot_capture(plan, arch, stage, ownership, originals):
    """Keep the admitted release inputs for the existing cross-version restore case."""
    lane = plan['lanes'][arch]
    directory = stage / 'fixtures/released-snapshot-capture'
    require(not directory.exists() and not directory.is_symlink(), 'unexpected released capture fixture')
    if (plan['mode'] != 'source' or 'snapshot.restore.sh' not in lane['selection']['cases']
            or not {'sandbox-ctl', 'sandbox-init', 'sandbox-runtime.bundle'} <= set(lane['products'])
            or ownership['bin/sandbox-init'] != 'sandboxer' or planned_product_unit(plan, 'sandbox-init') != 'runtime'):
        return
    directory.mkdir(parents=True)
    sums = []
    for name in ('cloud-hypervisor', 'sandbox-ctl', 'sandbox-runtime.bundle', 'vmlinux'):
        source = stage / 'bin' / name
        if name != 'sandbox-runtime.bundle':
            check_architecture(source, arch, kernel=name == 'vmlinux')
        if name in ('sandbox-ctl', 'cloud-hypervisor'):
            require(source.stat().st_mode & 0o111, 'baseline capture binary is not executable: ' + name)
        # Do not hardlink: applying a delta overwrites the selected product in place.
        shutil.copy2(source, directory / name)
        sums.append(f'{originals[name]}  {name}\n')
    (directory / 'SHA256SUMS').write_text(''.join(sums))
    (directory / 'aggregate').write_text(plan['baseline']['version'] + '\n')


def compose(plan, arch, assets, delta, output):
    plan_id = check_plan(plan)
    require(arch in ARCHES and output.name == arch and not output.exists(),
            "prepare needs a fresh, architecture-named destination")
    lane = plan["lanes"][arch]
    baseline = plan["baseline"]
    case_files = plan.get("case_files", {})
    expected_assets = {archive_name(unit, record["version"], arch): unit
                       for unit, record in baseline["units"].items()}
    require(set(baseline["units"]) == set(UNITS), "incomplete aggregate unit selection")
    expected_assets[f"platform-{baseline['version']}.tar.gz"] = "platform"
    records = {record["name"]: record for record in baseline["assets"]}
    require(len(records) == len(baseline["assets"]) and set(expected_assets) <= set(records),
            "aggregate lacks target assets; explicit ARM initialization is required")
    metadata = json.loads((delta / "outputs.json").read_text())
    require(metadata["plan_id"] == plan_id and metadata["arch"] == arch, "candidate input identity mismatch")
    require(metadata.get("test_revisions") == plan["test_revisions"], "build test pins differ from plan")
    require(set(metadata["products"]) == set(lane["products"]), "candidate product ownership differs from plan")
    require(set(metadata["tests"]) == set(plan["test_overlays"]), "candidate test ownership differs from plan")
    require(set(metadata.get("embedded", {})) == set(lane.get("embedded_products", [])),
            "candidate embedded ownership differs from plan")
    verify_helpers = helper_contract_module().verify
    require(metadata.get('helper_contract_sha256') == identity(plan['helper_contract']),
            'build helper contract differs from plan')
    helpers = planned_helpers(lane["selection"], plan["helper_contract"]) if plan["mode"] == "source" else {}
    if helpers:
        verify_helpers(delta / 'helpers', arch, plan['helper_contract'], metadata['helpers'], helpers)
    require(set(metadata.get("helpers", {})) == set(helpers), "test helper selection differs from plan")
    expected_delta = {"outputs.json"}
    for name, record in metadata["products"].items():
        file = delta / "bin" / name
        require(file.is_file() and not file.is_symlink() and digest(file) == record["sha256"],
                f"candidate digest mismatch: {name}")
        require(record["sources"] == plan["product_sources"][name], f"candidate source identity mismatch: {name}")
        expected_delta.add("bin/" + name)
    native = cluster_native_module()
    expected_delta.update(native.verify_delta(delta, arch, metadata, plan['product_sources']))
    egress = egress_native_module()
    expected_delta.update(egress.verify_delta(delta, arch, metadata, plan['product_sources']))
    for name, record in metadata.get("embedded", {}).items():
        file = delta / "embedded" / name
        require(file.is_file() and not file.is_symlink() and digest(file) == record["sha256"],
                f"candidate embedded digest mismatch: {name}")
        require(record["sources"] == plan["embedded_sources"][name], "embedded source identity mismatch")
        check_architecture(file, arch)
        expected_delta.add("embedded/" + name)
    for name, owner in helpers.items():
        file = delta / "helpers" / name
        record = metadata["helpers"][name]
        require(file.is_file() and not file.is_symlink() and digest(file) == record["sha256"],
                f"test helper identity mismatch: {name}")
        check_architecture(file, arch)
        expected_delta.add("helpers/" + name)
    for owner, files in metadata["tests"].items():
        directory = test_overlay_root(owner)
        root = delta / directory
        require(owner in OWNERS and tree_files(root) == files,
                f"candidate test directory digest mismatch: {owner}")
        for name in case_files[owner]:
            entry = overlay_case_path(owner, name)
            require(entry in files, f"missing pinned case: {owner}/{name}")
        if owner == "platform":
            require(all(platform_test_path(name) for name in files), "platform cannot replace another test owner")
        expected_delta.update(f"{directory}/{name}" for name in files)
    if 'node_infra' in plan:
        node = metadata.get('node_infra')
        require(isinstance(node, dict) and node.get('files') == tree_files(delta / 'node-infra'),
                'candidate node-infra asset bytes differ from build output')
        delivery = delivery_module()
        require(set(node['files']) == {
                    delivery.node_infra_archive(plan['node_infra']['version'], arch),
                    delivery.node_infra_docker_archive(plan['node_infra']['version'], arch),
                    delivery.node_infra_deploy_archive(plan['node_infra']['version']),
                    f'node-infra-{arch}.json', 'node-infra-index.json'},
                'candidate node-infra output set differs from the delivery contract')
        expected_delta.update('node-infra/' + name for name in node['files'])
    else:
        require('node_infra' not in metadata, 'unplanned candidate node-infra assets')
    require(set(tree_files(delta)) == expected_delta, "undeclared candidate overlay files")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{arch}.", dir=output.parent) as temporary:
        stage = Path(temporary) / arch
        stage.mkdir()
        ownership = unpack_baseline(assets, stage, expected_assets, baseline["assets"])
        originals = {name: digest(stage / "bin" / name) for name in PRODUCTS
                     if name not in OPTIONAL_LEGACY_PRODUCTS or (stage / "bin" / name).exists()}
        kernel_checksum = stage / "bin/vmlinux.sha256"
        if kernel_checksum.exists():
            require(kernel_checksum.read_bytes() == (originals["vmlinux"] + "  vmlinux\n").encode(),
                    "baseline kernel checksum differs from its kernel")
        original_embedded = runtime_payloads(stage, arch)
        stage_snapshot_capture(plan, arch, stage, ownership, originals)
        for name in lane["products"]:
            shutil.copy2(delta / "bin" / name, stage / "bin" / name)
        if 'cluster-ctl' in lane['products']:
            native.remove(stage)
            if 'cluster_native' in metadata:
                native.copy(delta, stage, arch)
        if 'connector-vpp' in lane['products']:
            egress.remove(stage)
            egress.copy(delta, stage, arch)
        if plan["mode"] == "source":
            shutil.rmtree(stage / "test/e2e")
            for owner in plan["test_overlays"]:
                source = delta / test_overlay_root(owner)
                if owner == "platform":
                    for path in list((stage / "test").rglob("*")):
                        relative_path = str(path.relative_to(stage / "test"))
                        if path.is_file() and platform_test_path(relative_path):
                            path.unlink()
                    shutil.copytree(source, stage / "test", dirs_exist_ok=True)
                else:
                    shutil.copytree(source, stage / "test/e2e" / owner)
        normalize_e2e_cases(stage, case_files, from_owners=plan["mode"] == "source")
        if plan['schema'] >= 4:
            capabilities_module().verify(stage / 'test/e2e/cases', plan['case_requirements'])
        products = {}
        for name, unit in PRODUCTS.items():
            path = stage / "bin" / name
            if name in OPTIONAL_LEGACY_PRODUCTS and name not in originals and name not in lane["products"]:
                continue
            require(path.is_file(), f"missing final product: {name}")
            if name not in ("vmlinux", "sandbox-runtime.bundle"):
                require(path.stat().st_mode & 0o111 and path.stat().st_mode & 0o7022 == 0,
                        f"selected product has unsafe or non-executable permissions: {name}")
            if name != "sandbox-runtime.bundle":
                check_architecture(path, arch, kernel=name == "vmlinux")
            actual = digest(path)
            candidate = name in lane["products"]
            require(actual == (metadata["products"][name]["sha256"] if candidate else originals[name]),
                    f"final product bytes differ from their origin: {name}")
            origin_unit = planned_product_unit(plan, name) if candidate else ownership["bin/" + name]
            products[name] = {"sha256": actual, "unit": origin_unit, "origin": "candidate" if candidate else "baseline",
                              "sources": plan["product_sources"][name] if candidate else baseline["units"][origin_unit]}
        native.validate(stage, arch)
        egress.validate(stage, arch)
        # This is derived metadata, not a build product or a required legacy
        # input. Never keep the old kernel's identity beside a selected delta.
        if kernel_checksum.exists() and "vmlinux" in lane["products"]:
            kernel_checksum.write_bytes((products["vmlinux"]["sha256"] + "  vmlinux\n").encode())
        for case in lane["selection"]["cases"]:
            path = stage / "test/e2e/cases" / case_name(case)
            require(path.is_file(), f"missing selected test entry: {case}")
        for directory in ("images", "manifests", "fixtures"):
            (stage / directory).mkdir(exist_ok=True)
        if 'node_infra' in plan:
            node = plan['node_infra']
            node_infra_module().install_inputs(delta / 'node-infra', stage, node['version'], arch,
                                               revision=node['source_revision'], components=node['components'])
        elif baseline.get('delivery') in delivery_module().NODE_INFRA_DELIVERIES:
            node = node_infra_module()
            for name in ({delivery_module().node_infra_archive(baseline['version'], arch),
                          delivery_module().node_infra_deploy_archive(baseline['version'])} |
                         ({delivery_module().node_infra_docker_archive(baseline['version'], arch)}
                          if baseline['delivery'] == delivery_module().NODE_INFRA_DELIVERY else set())):
                path = assets / name
                require(path.is_file() and not path.is_symlink() and path.stat().st_size == records[name]['size']
                        and 'sha256:' + digest(path) == records[name]['digest'], 'node-infra baseline asset differs: ' + name)
            node.install_inputs(assets, stage, baseline['version'], arch,
                                revision=baseline['sha'], components=baseline['units'])
        helper_records = metadata.get("helpers", {})
        if plan["mode"] == "exact-assets":
            package = stage / "test/e2e/helpers" / arch
            packaged_contract, declared_helpers = helper_contract_module().package(package, arch)
            require(packaged_contract == helper_contract_module().runtime(plan['helper_contract']),
                    'packaged runtime helper inventory differs from plan')
            helper_records = {}
            for name in planned_helpers(lane['selection'], packaged_contract):
                (stage / 'fixtures/bin').mkdir(exist_ok=True)
                shutil.copy2(package / name, stage / 'fixtures/bin' / name)
                helper_records[name] = declared_helpers[name]
        elif helpers:
            shutil.copytree(delta / "helpers", stage / "fixtures/bin")
        expected_init = products["sandbox-init"]["sha256"] if "sandbox-init" in lane["products"] else original_embedded["init"]
        expected_envd = metadata.get("embedded", {}).get("envd", {}).get("sha256", original_embedded["envd"])
        if "sandbox-runtime.bundle" in lane["products"]:
            embedded = runtime_payloads(stage, arch, expected_init, expected_envd)
        else:
            embedded = original_embedded
            require(embedded["init"] == expected_init and embedded["envd"] == expected_envd,
                    "embedded init differs from the selected product")
            for name in ("flatten-ctl", "mkfs.erofs"):
                if name in embedded:
                    require(embedded[name] == products[name]["sha256"], f"embedded {name} differs from the selected product")
        # Prepared workspaces need only selected executables and runtime fields.
        packaged_helpers = stage / 'test/e2e/helpers'
        if packaged_helpers.exists():
            shutil.rmtree(packaged_helpers)
        helper_contract_module().install_reader(stage)
        provenance = {"schema": 2, "plan_id": plan_id, "arch": arch,
                      "products": {name: {"sha256": row["sha256"]} for name, row in products.items()},
                      "selection": lane["selection"],
                      "embedded": embedded, "helpers": helper_records, "helper_contract": helper_contract_module().runtime(plan["helper_contract"]),
                      "files": tree_files(stage), "modes": tree_modes(stage)}
        if plan['schema'] >= 4:
            provenance['case_requirements'] = plan['case_requirements']
            provenance['runner_configuration_sha256'] = plan['runner_configuration']['sha256']
        (stage / "provenance.json").write_bytes(canonical(provenance) + b"\n")
        stage.rename(output)
    return provenance


def verify_workspace(workspace, plan, arch):
    provenance = json.loads((workspace / "provenance.json").read_text())
    if plan['schema'] >= 4:
        require(provenance.get('case_requirements') == plan['case_requirements'] and
                provenance.get('runner_configuration_sha256') == plan['runner_configuration']['sha256'],
                'prepared capability contract differs from plan')
        capabilities_module().verify(workspace / 'test/e2e/cases', plan['case_requirements'])
    require(provenance["plan_id"] == check_plan(plan) and provenance["arch"] == arch,
            "prepared workspace has the wrong plan/architecture")
    actual = tree_files(workspace)
    del actual["provenance.json"]
    require(actual == provenance["files"], "prepared workspace changed after composition")
    modes = tree_modes(workspace)
    del modes["provenance.json"]
    require(modes == provenance["modes"], "prepared workspace permissions changed")
    require(provenance["selection"] == plan["lanes"][arch]["selection"], "selected cases changed after preparation")
    if 'helper_contract' in plan:
        require(provenance.get('helper_contract') == helper_contract_module().runtime(plan['helper_contract']), 'prepared helper contract changed')
        names = planned_helpers(plan['lanes'][arch]['selection'], plan['helper_contract'])
        helper_contract_module().verify(workspace / 'fixtures/bin', arch, plan['helper_contract'],
                                        provenance.get('helpers'), names)
    return provenance


def workbench_cases(case_files, arch, *, native_full=False):
    cases = set(suite_selection(['platform'], arch, case_files, native_full=native_full)['cases'])
    if arch == 'aarch64' and not native_full:
        extra = {'sandbox.lifecycle.sh', 'snapshot.restore.sh', 'network.tapfd.sh'}
        require(extra <= set().union(*(set(names) for names in case_files.values())), 'missing declared ARM workbench KVM/network cases')
        cases |= extra
    return sorted(cases)


def external_image_requests(cases, arch):
    """Use the same input selector as the shipped public preparation entry."""
    spec = importlib.util.spec_from_file_location('qualified_public_workspace', ROOT / 'test/e2e/lib/workspace.py')
    workspace = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(workspace)
    return workspace.external_image_requests(cases, arch)


def external_image_identities(cases, arch, images):
    """Bind image contents, independently of Docker-save tar representation."""
    require(isinstance(images, dict), 'missing prepared external image identities')
    selected = {}
    for label, request in external_image_requests(cases, arch).items():
        record = images.get(label, {})
        require(isinstance(record, dict) and all(record.get(key) == value for key, value in request.items())
                and re.fullmatch(r'sha256:[0-9a-f]{64}', record.get('image_id', '')),
                'prepared external image differs from its selected reference/platform')
        selected[label] = dict(request, image_id=record['image_id'])
    return selected


def workbench_result_arches(plan):
    """Saved plans keep both old records; new ARM evidence is its product run."""
    if plan is None or 'workbench_qualification' not in plan:
        return ARCHES
    import execution_images
    require(plan['workbench_qualification'] == execution_images.QUALIFICATION,
            'unsupported Workbench qualification policy')
    return ('x86_64',)


def check_workbench_results(version, source_sha, results, *, expected_assets, case_files, plan=None, validation=None):
    """Bind system/offline evidence to each tested image and outer archive."""
    required = workbench_result_arches(plan)
    require(isinstance(results, dict) and set(results) == set(required), 'required workbench architecture results differ')
    for arch, record in results.items():
        if record.get('qualification_scope') == 'native-grouped':
            import workbench_groups
            workbench_groups.check_record(version, source_sha, record, arch=arch,
                                          expected_assets=expected_assets, case_files=case_files)
        else:
            require('runtime_groups' not in record, 'group evidence requires its explicit format and scope')
            check_workbench_record(version, source_sha, record, arch=arch,
                                   expected_assets=expected_assets, case_files=case_files)
            if record.get('qualification_scope') == 'delivery-contract':
                check_workbench_product_execution(plan, validation, record, arch)

    if required == ('x86_64',):
        require(results['x86_64'].get('qualification_scope') == 'delivery-contract',
                'new Workbench qualification requires native offline delivery')
        check_workbench_product_identity(plan, validation, 'aarch64', all_cases=False)
    if results['x86_64'].get('qualification_scope') == 'native-grouped':
        require(results['x86_64']['authorization']['arm_result_sha256'] == identity(results['aarch64']),
                'ARM runtime result differs from authenticated producer evidence')
    return results


def check_workbench_product_identity(plan, validation, arch, *, all_cases=True):
    """Bind actual Workbench groups to the native staged image and all cases."""
    import execution_images
    require(isinstance(plan, dict) and isinstance(validation, dict) and
            plan.get('mode') == 'exact-assets' and plan['baseline'].get('staged'),
            'delivery contract requires exact product execution evidence')
    require(validation == collect_results(plan, validation.get('architectures', {})),
            'product validation differs from the admitted plan')
    selected = plan.get('execution_images', {}).get(arch, {})
    require(selected.get('kind') == execution_images.STAGED, 'product execution requires the staged image')
    rows = expand_shards(plan, arch, validation['architectures'][arch])
    cases = sorted(case for row in rows.values() for case in row['cases'])
    require(cases == workbench_cases(plan['case_files'], arch, native_full=True),
            'product execution must cover the complete Workbench case inventory exactly once')
    tested = 0
    for name, row in rows.items():
        group = plan['lanes'][arch]['groups'][name]
        profile = plan['runner_configuration']['value']['profiles'][group['profile']]
        if profile['executor'] != 'workbench-system':
            require(not all_cases, 'product cases did not execute in the tested delivery image')
            continue  # Hosted ARM native cases retain their existing execution gate.
        tested += 1
        if group['runtime'] == 'system':
            require(row.get('environment') == {'kind': 'workbench-system', 'image_id': selected['image_id']},
                    'system product case claims another delivery environment')
        execution = row.get('execution', {})
        require(execution.get('executor') == 'workbench-system' and
                execution.get('image_id') == selected['image_id'] and
                execution.get('reference') == selected['reference'],
                'product cases did not execute in the tested delivery image')
    require(tested > 0, 'staged Workbench image has no actual product execution')
    return selected, rows


def check_workbench_product_execution(plan, validation, record, arch):
    """Join native offline/isolation checks to the existing product execution."""
    selected, rows = check_workbench_product_identity(plan, validation, arch)
    require(record['plan_id'] == identity(plan) and record['framework_sha'] == plan['framework_sha'] and
            record['test_revisions'] == plan['test_revisions'] and
            selected['image_id'] == record['image_id'] and selected['sha256'] == record['sha256'],
            'delivery contract and product execution have different image/source identities')
    offline_images = record.get('external_images')
    require(offline_images == external_image_identities(record['planned_cases'], arch, offline_images),
            'delivery preparation has unexpected external image identities')
    for row in rows.values():
        require(row.get('external_images') == offline_images,
                'product execution and offline delivery preparation used different external images')


def check_workbench_record(version, source_sha, record, *, arch, expected_assets, case_files, selected_cases=None):
    """Original native/ARM checks, also used on each independently prepared group."""
    name = f'workbench-{arch}-{version.removeprefix("release-")}.tar.gz'
    require(record.get('conclusion') == 'success' and record.get('arch') == arch
            and record.get('aggregate_version') == version and record.get('source_revision') == source_sha,
            'workbench validation has another source/version/architecture or did not pass')
    require(record.get('archive') == name and 'sha256:' + record.get('sha256', '') == expected_assets.get(name)
            and re.fullmatch(r'sha256:[0-9a-f]{64}', record.get('image_id', '')),
            'workbench validation differs from staged archive/image identity')
    require(type(record.get('size')) is int and 0 < record['size'] < 2 * 1024**3,
            'workbench compressed archive must be smaller than 2 GiB')
    scope = record.get('qualification_scope')
    require(scope in ('system', 'native-full') or (arch == 'aarch64' and scope == 'artifact-only')
            or (arch == 'x86_64' and scope == 'delivery-contract'),
            'workbench requires an explicit supported qualification scope')
    require(record.get('imported_image_id') == record['image_id']
            and record.get('release_inputs_verified') is True,
            'workbench archive import and release input verification are required')
    require(record.get('input_assets') == expected_assets, 'workbench input assets differ from the aggregate')
    for key in ('compression_seconds', 'import_seconds', 'wall_seconds',
                *(('start_seconds',) if scope != 'artifact-only' else ())):
        value = record.get(key)
        require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
                'missing or invalid workbench measurement: ' + key)
    disk = record.get('disk', {})
    require(type(record.get('retained_task_bytes')) is int and record['retained_task_bytes'] >= 0
            and all(type(disk.get(key)) is int and disk[key] >= 0 for key in ('used_before', 'peak_used', 'peak_increase'))
            and disk['peak_used'] >= disk['used_before']
            and disk['peak_increase'] == disk['peak_used'] - disk['used_before'],
            'missing or inconsistent workbench disk measurements')
    if scope == 'artifact-only':
        require(record.get('cases') == [] and record.get('planned_cases') == workbench_cases(case_files, arch),
                'artifact-only qualification must distinguish planned cases from execution')
        require(not any(key in record for key in ('offline', 'empty_private_daemon', 'empty_private_podman', 'isolation', 'preflight',
                    'apparmor', 'timings', 'provenance_sha256', 'start_seconds', 'preparation_network', 'execution_network')),
                'artifact-only qualification cannot claim system or offline execution')
        return
    require(record.get('offline') is True and record.get('empty_private_daemon') is True,
            'workbench requires offline preparation from empty private Docker state')
    require(record.get('preparation_network') == 'none' and record.get('execution_network') == 'owned-bridge',
            'workbench must block preparation fetches and retain the real guest-egress execution gate')
    require(record.get('isolation', {}).get('complete') is True
            and record['isolation'].get('image') == record['image_id'], 'workbench isolation did not pass on the tested image')
    preflight = record.get('preflight', {})
    require(all(preflight.get(key) == value for key, value in {
        'arch': arch, 'page_size': 4096, 'kvm': 'api-12', 'tun': 'create-close',
        'uffd': 'api-ioctl', 'bpf': 'create-pin-remove'}.items()), 'workbench native system preflight did not pass')
    require(preflight.get('docker', {}).get('driver') == 'overlay2'
            and preflight['docker'].get('root') == '/var/lib/docker'
            and preflight.get('containerd') == {'root': '/var/lib/containerd', 'state': '/run/containerd'},
            'workbench daemons do not use their private storage')
    if delivery_module().node_infra_deploy_archive(version) in expected_assets:
        require(record.get('empty_private_podman') is True,
                'node-infra requires offline preparation from empty private Podman state')
        require(all(preflight.get('podman', {}).get(key) == value for key, value in {
                    'graphroot': '/var/lib/containers/storage', 'runroot': '/run/containers/storage',
                    'driver': 'overlay', 'rootless': False, 'cgroup_version': 'v2'}.items())
                and preflight.get('quadlet', {}).get('delegation') == 'split',
                'node-infra requires the private rootful Podman and delegated Quadlet preflight')
    if scope == 'delivery-contract':
        require(record.get('cases') == [] and 'timings' not in record and
                record.get('planned_cases') == workbench_cases(case_files, arch, native_full=True) and
                re.fullmatch(r'[0-9a-f]{64}', record.get('provenance_sha256', '')),
                'delivery contract must distinguish offline preparation from product execution')
        return
    require(record.get('cases') == (selected_cases if selected_cases is not None else workbench_cases(case_files, arch, native_full=scope == 'native-full')) and record.get('timings'),
            'workbench cases differ from the complete declared selection')
    check_timings(record['timings'], record['cases'])
    require(re.fullmatch(r'[0-9a-f]{64}', record.get('provenance_sha256', '')),
            'missing workbench prepared-workspace provenance digest')

def check_registry_binding(version, binding):
    registry = binding.get('registry', {})
    require(registry.get('reference') == 'ghcr.io/kuasar-sandbox/workbench:' + version.removeprefix('release-')
            and re.fullmatch(r'sha256:[0-9a-f]{64}', registry.get('digest', '')), 'missing aggregate registry identity')
    records = registry.get('architectures', {})
    require(set(records) == set(ARCHES), 'registry must select both native architectures')
    for arch, row in records.items():
        result = binding['workbench'][arch]
        require(re.fullmatch(r'sha256:[0-9a-f]{64}', row.get('digest', ''))
                and isinstance(row.get('size'), int) and row['size'] > 0
                and row.get('image_id') == result['image_id']
                and row.get('archive_sha256') == result['sha256'], 'registry/offline workbench identity differs')
    return registry


def collect_results(plan, results):
    require(set(results) == set(ARCHES), "both architecture results are required")
    for arch in ARCHES:
        record = results[arch]
        require(record["plan_id"] == check_plan(plan) and record["arch"] == arch,
                "result belongs to a different plan or architecture")
        require(record["conclusion"] == "success" and record["selection"] == plan["lanes"][arch]["selection"],
                f"selected {arch} validation did not pass")
        require(record.get("test_revisions") == plan["test_revisions"], "result test pins differ from plan")
        shards = expand_shards(plan, arch, record)
        if record.get('performance') is not None:
            shards['performance'] = record['performance']
        require(record == collect_shard_results(plan, arch, shards), 'architecture execution evidence differs from plan')
    return {"plan_id": identity(plan), "test_revisions": plan["test_revisions"], "architectures": results}


SHARD_COMMON = ('arch', 'plan_id', 'test_revisions', 'provenance_sha256', 'preparation_environment')


def expand_shards(plan, arch, record):
    """Losslessly restore shared fields; compact evidence cannot override them."""
    if plan['schema'] < 4:
        return dict(record['shards'])
    require(record.get('result_format') == 'capability-groups-v1', 'missing capability result format')
    expected = plan_shards(plan, arch)
    require(set(record['shards']) == set(expected), 'missing or unexpected compact capability group')
    result = {}
    for name, row in record['shards'].items():
        require(not set((*SHARD_COMMON, 'shard', 'cases')) & row.keys(), 'group overrides shared execution evidence')
        result[name] = dict(row, **{key: record[key] for key in SHARD_COMMON}, shard=name, cases=expected[name])
    return result


def check_timings(timings, cases):
    require(isinstance(timings, list) and [record['case'] for record in timings] == cases,
            'missing or duplicated case execution evidence')
    require(all(type(record['exit_code']) is int and record['exit_code'] == 0 and
                type(record['wall_seconds']) in (int, float) and
                math.isfinite(record['wall_seconds']) and record['wall_seconds'] >= 0
                for record in timings), 'case execution did not pass')


def requires_clean_runtime(arch, shard):
    return shard in {'storage', 'snapshot'} or (arch == 'aarch64' and shard == 'image')


def check_clean_environment(environment):
    require(isinstance(environment, dict) and environment.get('kind') == 'clean-container' and
            environment.get('verified') is True and environment.get('compilers') == [] and
            environment.get('component_source_trees') == [] and
            re.fullmatch(r'sha256:[0-9a-f]{64}', environment.get('image_id', '')),
            'missing source/compiler-free execution evidence')


def collect_shard_results(plan, arch, results):
    check_plan(plan)
    expected = plan_shards(plan, arch)
    performance = plan['lanes'][arch]['performance']
    require(set(results) == set(expected) | ({'performance'} if performance else set()),
            f"missing or unexpected {arch} validation results")
    prepared = set()
    for shard, cases in expected.items():
        result = results[shard]
        require(result["arch"] == arch and result["shard"] == shard and result["plan_id"] == check_plan(plan),
                "shard result has the wrong immutable input identity")
        require(result["conclusion"] == "success" and result["cases"] == cases,
                "selected shard validation did not pass")
        check_timings(result['timings'], cases)
        if cases:
            check_clean_environment(result.get('preparation_environment'))
        group = plan['lanes'][arch].get('groups', {}).get(shard)
        if group is not None:
            import capability_routing
            capability_routing.check_result(plan, arch, shard, result)
        if (group is not None and group['runtime'] == 'runtime-only') or (group is None and requires_clean_runtime(arch, shard)):
            check_clean_environment(result.get('environment'))
        require(result.get("test_revisions") == plan["test_revisions"], "shard test pins differ from plan")
        require(re.fullmatch(r"[0-9a-f]{64}", result["provenance_sha256"]), "missing prepared input identity")
        prepared.add(result["provenance_sha256"])
    if performance:
        result = results['performance']
        require(result['arch'] == arch and result['plan_id'] == identity(plan) and
                result['test_revisions'] == plan['test_revisions'] and result['conclusion'] == 'success' and
                result['checks'] == performance, 'independent performance gate did not pass')
        check_timings(result['timings'], performance)
        prepared.add(result['provenance_sha256'])
    require(len(prepared) == 1 or (not expected and not performance), "shards executed different prepared workspaces")
    record = {"arch": arch, "plan_id": identity(plan), "conclusion": "success",
            "selection": plan["lanes"][arch]["selection"], "shards": {key: results[key] for key in expected},
            "performance": results.get('performance'), "provenance_sha256": prepared.pop() if prepared else None,
            "test_revisions": plan["test_revisions"]}
    if plan['schema'] >= 4:
        environments = [results[key]['preparation_environment'] for key in expected]
        require(not environments or all(value == environments[0] for value in environments),
                'groups disagree on the common preparation environment')
        record.update(result_format='capability-groups-v1',
                      preparation_environment=environments[0] if environments else None)
        record['shards'] = {name: {key: value for key, value in row.items()
                                  if key not in (*SHARD_COMMON, 'shard', 'cases')}
                            for name, row in record['shards'].items()}
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("compose", "verify", "results", "shard-results"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--arch", choices=ARCHES)
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--delta", type=Path)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--results", type=Path)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    if args.command == "compose":
        compose(plan, args.arch, args.assets, args.delta, args.workspace)
    elif args.command == "verify":
        verify_workspace(args.workspace, plan, args.arch)
    elif args.command == "results":
        result = collect_results(plan, {arch: json.loads((args.results / f"{arch}.json").read_text()) for arch in ARCHES})
        print(json.dumps(result, sort_keys=True))
    else:
        result = collect_shard_results(plan, args.arch, {
            path.stem: json.loads(path.read_text()) for path in args.results.glob("*.json")})
        print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
