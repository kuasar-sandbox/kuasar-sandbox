#!/usr/bin/env python3
"""Contract regressions using real archives and EROFS, without running payloads."""
import copy
import csv
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import artifacts as subject
from test_fixtures import restore_using, helper_contract
import transport
from test_fixtures import CASES, WORKBENCH_CASES, selection, select_plan, architecture_result, workbench_results, registry_binding
from test_fixtures import native_cluster_fixtures, native_cluster_elf_record
from test_fixtures import native_egress_files


def test_revisions(sha="d" * 40):
    return subject.release_test_revisions({owner: sha for owner in subject.OWNERS if owner != "platform"}, sha)


def elf(arch, marker):
    header = bytearray(64)
    header[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<H", header, 18, {"x86_64": 62, "aarch64": 183}[arch])
    return bytes(header) + marker.encode()


def kernel(arch):
    if arch == "x86_64":
        return elf(arch, "kernel")
    header = bytearray(64)
    struct.pack_into("<Q", header, 16, 4096)
    header[56:60] = b"ARM\x64"
    return bytes(header) + bytes(4096 - 64)


def archive(path, files):
    with tarfile.open(path, "w:gz") as output:
        for name, content in files.items():
            entry = tarfile.TarInfo("./" + name)
            entry.size, entry.mode = len(content), 0o644 if name == "bin/vmlinux.sha256" else 0o755
            output.addfile(entry, io.BytesIO(content))
    return {"name": path.name, "size": path.stat().st_size, "digest": "sha256:" + subject.digest(path)}


def runtime(root, arch, files, *, without_mkfs=False):
    tree = root / f"runtime-{arch}"
    for name, source in (("sbin/init", "sandbox-init"), ("opt/sandbox-runtime/bin/flatten-ctl", "flatten-ctl"),
                         ("opt/sandbox-runtime/bin/mkfs.erofs", "mkfs.erofs"), ("opt/sandbox-runtime/bin/envd", None)):
        if source == "mkfs.erofs" and without_mkfs:
            continue
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(files[source] if source else elf(arch, "envd"))
        path.chmod(0o755)
    image = root / f"{arch}.erofs"
    subprocess.run(["mkfs.erofs", "--all-root", "-T0", str(image), str(tree)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    def footer(digest):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as data:
            entry = zipfile.ZipInfo(".kuasar.digest." + digest, (1980, 1, 1, 0, 0, 0))
            entry.external_attr = 0o100444 << 16
            data.writestr(entry, b"")
        return output.getvalue()
    content = image.read_bytes()
    prefix = content + bytes((2 << 20) - len(footer("0" * 64)) - len(content))
    return prefix + footer(hashlib.sha256(prefix).hexdigest())


class EgressProductContracts(unittest.TestCase):
    def test_native_and_control_changes_select_the_paired_product(self):
        self.assertEqual(subject.changed_products({'connector':['egress/vpp/plugins/egress_geneve/geneve.c']}), ['connector-vpp'])
        self.assertEqual(subject.changed_products({'connector':['pkg/egress/config.go']}), ['connector-ctl','connector-vpp'])
        self.assertNotIn('connector-vpp',subject.GO_PRODUCTS)
        self.assertIn('connector-vpp',subject.OPTIONAL_LEGACY_PRODUCTS)

    def test_native_recipe_patch_and_reader_inputs_select_vpp(self):
        for path in ('native-deps/Makefile', 'native-deps/deps/vpp-source.json',
                     'native-deps/deps/vpp-patches/0001-policy.patch', 'scripts/vpp-runtime.py'):
            with self.subTest(path=path):
                self.assertEqual(subject.changed_products({'connector': [path]}), ['connector-vpp'])

    def test_native_network_acceptance_is_selected_on_both_architectures(self):
        cases=copy.deepcopy(CASES)
        cases['connector']=sorted(cases['connector']+['network.egress.sh'])
        for arch in subject.ARCHES:
            selected=subject.suite_selection(['connector'],arch,cases)
            self.assertIn('network.egress.sh',selected['cases'])
            self.assertIn('connector-vpp',selected['required_products'])

class BaselineInitOwnershipContracts(unittest.TestCase):
    """Real archive admission checks; no image construction or payload execution."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.assets = self.root / "assets"
        self.assets.mkdir()

    def inputs(self, units):
        selected, records = {}, []
        for unit, files in units.items():
            version = (unit + "-" if unit in ("runtime", "vmlinux") else "") + "v1.2.3"
            name = subject.archive_name(unit, version, "x86_64")
            selected[name] = unit
            records.append(archive(self.assets / name, files))
        return selected, records

    def test_default_unpack_keeps_current_producer_ownership(self):
        selected, _ = self.inputs({"sandboxer": {"bin/sandbox-init": b"init"}})
        with self.assertRaisesRegex(ValueError, "sandboxer cannot own bin/sandbox-init"):
            subject.unpack(self.assets / next(iter(selected)), self.root / "output", "sandboxer", {})
        self.assertEqual(subject.PRODUCTS["sandbox-init"], "runtime")

    def test_selected_baseline_retains_the_actual_init_owner(self):
        for owner in ("sandboxer", "runtime"):
            with self.subTest(owner=owner):
                selected, records = self.inputs({owner: {"bin/sandbox-init": owner.encode()}})
                output = self.root / owner
                ownership = subject.unpack_baseline(self.assets, output, selected, records)
                self.assertEqual(ownership["bin/sandbox-init"], owner)
                self.assertEqual((output / "bin/sandbox-init").read_bytes(), owner.encode())

    def test_duplicate_init_is_rejected_even_when_bytes_match(self):
        selected, records = self.inputs({owner: {"bin/sandbox-init": b"same init"}
                                         for owner in ("sandboxer", "runtime")})
        with self.assertRaisesRegex(ValueError, "conflicting archive ownership: bin/sandbox-init"):
            subject.unpack_baseline(self.assets, self.root / "output", selected, records)

    def test_missing_init_cannot_be_hidden_by_other_products(self):
        selected, records = self.inputs({"sandboxer": {"bin/sandbox-ctl": b"host"},
                                         "runtime": {"bin/flatten-ctl": b"flatten"}})
        with self.assertRaisesRegex(ValueError, "baseline is missing bin/sandbox-init"):
            subject.unpack_baseline(self.assets, self.root / "output", selected, records)

    def test_baseline_exception_is_limited_to_init_and_its_two_owners(self):
        for owner, product in (("orchestrator", "sandbox-init"), ("runtime", "sandbox-ctl")):
            with self.subTest(owner=owner, product=product):
                selected, records = self.inputs({owner: {"bin/" + product: b"unexpected"}})
                with self.assertRaisesRegex(ValueError, owner + " cannot own bin/" + product):
                    subject.unpack_baseline(self.assets, self.root / (owner + product), selected, records)

    def test_every_asset_is_verified_before_any_extraction(self):
        selected, records = self.inputs({"sandboxer": {"bin/sandbox-init": b"init"},
                                         "runtime": {"bin/flatten-ctl": b"flatten"}})
        for field, value in (("size", records[-1]["size"] + 1), ("digest", "sha256:" + "0" * 64)):
            with self.subTest(field=field):
                invalid = copy.deepcopy(records)
                invalid[-1][field] = value
                output = self.root / field
                with self.assertRaisesRegex(ValueError, "baseline asset digest mismatch"):
                    subject.unpack_baseline(self.assets, output, selected, invalid)
                self.assertFalse(output.exists())

    def test_selected_asset_records_must_be_present_and_unique(self):
        selected, records = self.inputs({"runtime": {"bin/sandbox-init": b"init"}})
        for invalid in ([], records + records):
            with self.subTest(records=len(invalid)):
                with self.assertRaisesRegex(ValueError, "baseline lacks unique selected asset records"):
                    subject.unpack_baseline(self.assets, self.root / "output", selected, invalid)

    def test_matching_bytes_through_a_symlink_are_not_a_selected_asset(self):
        selected, records = self.inputs({"runtime": {"bin/sandbox-init": b"init"}})
        path = self.assets / next(iter(selected))
        target = path.with_suffix(".real")
        path.rename(target)
        path.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "baseline asset digest mismatch"):
            subject.unpack_baseline(self.assets, self.root / "output", selected, records)

    def test_source_repack_reads_the_same_verified_baseline_contract(self):
        spec = importlib.util.spec_from_file_location("build_artifacts", Path(__file__).with_name("build-artifacts.py"))
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        _, records = self.inputs({"sandboxer": {"bin/sandbox-ctl": b"host"},
                                  "runtime": {"bin/sandbox-init": b"runtime init"}})
        plan = {"baseline": {"units": {"sandboxer": {"version": "v1.2.3"},
                                       "runtime": {"version": "runtime-v1.2.3"}}, "assets": records}}
        output = self.root / "build-baseline"
        builder.baseline_tree(plan, "x86_64", self.assets, output)
        self.assertEqual((output / "bin/sandbox-init").read_bytes(), b"runtime init")
        plan["baseline"]["assets"][-1]["digest"] = "sha256:" + "0" * 64
        rejected = self.root / "rejected-baseline"
        with self.assertRaisesRegex(ValueError, "baseline asset digest mismatch"):
            builder.baseline_tree(plan, "x86_64", self.assets, rejected)
        self.assertEqual(list(rejected.iterdir()), [])


class ReleasedSnapshotCaptureContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'bin').mkdir()
        self.files = {name: elf('x86_64', 'released ' + name) for name in ('sandbox-ctl', 'cloud-hypervisor')}
        self.files.update({'sandbox-runtime.bundle': b'released runtime', 'vmlinux': kernel('x86_64')})
        for name, data in self.files.items():
            path = self.root / 'bin' / name
            path.write_bytes(data)
            path.chmod(0o755)
        self.sums = {name: subject.digest(self.root / 'bin' / name) for name in self.files}
        self.lane = {'selection': {'cases': ['snapshot.restore.sh']},
                     'products': ['sandbox-ctl', 'sandbox-init', 'sandbox-runtime.bundle']}
        self.plan = {'mode': 'source', 'lanes': {'x86_64': self.lane}, 'baseline': {'version': 'release-v1.2.3'}}
        self.ownership = {'bin/sandbox-init': 'sandboxer'}
        self.fixture = self.root / 'fixtures/released-snapshot-capture'

    def stage(self):
        subject.stage_snapshot_capture(self.plan, 'x86_64', self.root, self.ownership, self.sums)

    def test_old_capture_survives_replacement_of_every_selected_binary(self):
        self.stage()
        for name, old in self.files.items():
            (self.root / 'bin' / name).write_bytes(b'candidate')
            self.assertEqual((self.fixture / name).read_bytes(), old)
        self.assertEqual((self.fixture / 'aggregate').read_text(), 'release-v1.2.3\n')
        verify = ['sha256sum', '--check', '--strict', 'SHA256SUMS']
        subprocess.run(verify, cwd=self.fixture, check=True, capture_output=True)
        (self.fixture / 'sandbox-runtime.bundle').write_bytes(b'wrong runtime')
        self.assertNotEqual(subprocess.run(verify, cwd=self.fixture, capture_output=True).returncode, 0)

    def test_existing_case_selection_and_same_generation_do_not_activate_cutover(self):
        for target, key, value in ((self.plan, 'mode', 'exact-assets'),
                                   (self.lane, 'selection', {'cases': ['snapshot.capture.sh']}),
                                   (self.lane, 'products', ['sandbox-ctl']),
                                   (self.ownership, 'bin/sandbox-init', 'runtime'),
                                   (self.plan, 'init_source_unit', 'sandboxer')):
            with self.subTest(key=key), patch.dict(target, {key: value}):
                self.stage()
                self.assertFalse(self.fixture.exists())


class GuestSourceCutoverContracts(unittest.TestCase):
    def test_pid1_and_protocol_changes_rebuild_their_actual_consumers(self):
        self.assertEqual(set(subject.changed_products({'guest-runtime': ['cmd/sandbox-init/main.go']})),
                         {'sandbox-init', 'sandbox-runtime.bundle'})
        self.assertEqual(set(subject.changed_products({'guest-runtime': ['pkg/guestabi/proto/proto.go']})),
                         {'sandbox-init', 'sandbox-runtime.bundle', 'sandbox-ctl', 'node-ctl'})
        self.assertNotIn('sandbox-init', subject.changed_products({'sandboxer': ['pkg/guestlink/pinger.go']}))
        self.assertEqual(subject.changed_products({'guest-runtime': ['pkg/guestabi/proto/proto_test.go']}), [])

    def test_historical_source_still_builds_and_attributes_pid1_to_its_owner(self):
        products = subject.changed_products({'sandboxer': ['cmd/sandbox-init/main.go']}, init_unit='sandboxer')
        self.assertIn('sandbox-init', products)
        self.assertIn('sandbox-runtime.bundle', products)
        self.assertNotIn('sandbox-init', subject.changed_products({'guest-runtime': ['Makefile']},
                                                                 init_unit='sandboxer'))
        plan = {'init_source_unit': 'sandboxer'}
        self.assertEqual(subject.planned_product_unit(plan, 'sandbox-init'), 'sandboxer')
        self.assertEqual(subject.planned_product_unit(plan, 'flatten-ctl'), 'runtime')
        with self.assertRaisesRegex(ValueError, 'invalid selected init'):
            subject.planned_product_unit({'init_source_unit': 'connector'}, 'sandbox-init')

    def test_guest_changes_retain_host_case_coverage_without_expanding_arm_capabilities(self):
        changes = {'guest-runtime': ['cmd/sandbox-init/main.go']}
        selected = subject.suite_selection(['guest-runtime'], 'x86_64', CASES, changes=changes, source_pr=True)
        host = subject.suite_selection(['sandboxer'], 'x86_64', CASES, source_pr=True)
        self.assertLessEqual(set(host['cases']), set(selected['cases']))
        arm = subject.suite_selection(['guest-runtime'], 'aarch64', CASES, changes=changes, source_pr=True)
        self.assertFalse(set(arm['cases']) & set(CASES['sandboxer']))
        flat = subject.suite_selection(['guest-runtime'], 'x86_64', CASES,
                                       changes={'guest-runtime': ['cmd/flatten-ctl/main.go']}, source_pr=True)
        self.assertFalse(any(name.startswith('snapshot.') for name in flat['cases']))

    def test_resolver_and_helper_closures_use_guest_source_without_a_back_edge(self):
        import go_workspace
        spec = importlib.util.spec_from_file_location('cutover_resolver', Path(__file__).with_name('resolve-artifacts.py'))
        resolver = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(resolver)
        sources = {owner: {'sha': str(index) * 40} for index, owner in enumerate(subject.OWNERS, 1)}
        products_to_build = ['sandbox-init', 'sandbox-runtime.bundle', 'sandbox-ctl', 'node-ctl']
        with tempfile.TemporaryDirectory() as directory:
            roots = {owner: Path(directory) / owner for owner in ('sandboxer', 'orchestrator')}
            for owner, root in roots.items():
                root.mkdir()
                (root / 'go.mod').write_text(f'module github.com/kuasar-sandbox/{owner}\n')
            historical = resolver.product_source_map(products_to_build, sources, 'f' * 40, roots=roots)
            self.assertEqual(historical['sandbox-init'], {'kuasar-sandbox/guest-runtime': sources['guest-runtime']['sha']})
            for name in ('sandbox-ctl', 'node-ctl'):
                self.assertNotIn('kuasar-sandbox/guest-runtime', historical[name])
            (roots['sandboxer'] / 'go.mod').write_text(
                'module github.com/kuasar-sandbox/sandboxer\nrequire github.com/kuasar-sandbox/guest-runtime v0.2.0\n')
            # An old orchestrator can use a new sandboxer that imports the Guest ABI.
            products = resolver.product_source_map(products_to_build, sources, 'f' * 40, roots=roots)
        self.assertEqual(set(products['sandbox-init']), {'kuasar-sandbox/guest-runtime'})
        self.assertEqual(set(products['sandbox-runtime.bundle']),
                         {'kuasar-sandbox/guest-runtime', 'kuasar-sandbox/accelerator'})
        for name in ('sandbox-ctl', 'node-ctl'):
            self.assertIn('kuasar-sandbox/guest-runtime', products[name])
        for owner in ('sandboxer', 'orchestrator'):
            self.assertIn('guest-runtime', go_workspace.closure([owner]))
        self.assertNotIn('sandboxer', go_workspace.closure(['guest-runtime']))


class RuntimeGeneratorContract(unittest.TestCase):
    def test_only_a_linked_external_module_selects_the_go_contract(self):
        module = "github.com/kuasar-sandbox/go-erofs"
        for text, status, expected in [
                ("\tdep\t" + module + "\tv0.0.0-20261014160540-827da6f90114\th1:fixture\n", 0, True),
                ("\tdep\t" + module + "/other\tv1.0.0\th1:fixture\n", 0, False),
                ("\tdep\t" + module + "\tv1.0.0\n", 0, False),
                ("\tdep\t" + module + "\tv1.0.0\th1:fixture\n", 1, False),
                ("not a Go executable", 0, False)]:
            with self.subTest(text=text, status=status), patch.object(subject.subprocess, 'run',
                    return_value=subprocess.CompletedProcess([], status, stdout=text.replace("\t", "^I").replace("\n", r"\n").encode())) as inspect:
                self.assertEqual(subject.runtime_uses_go_erofs(Path('/selected/flatten-ctl')), expected)
                self.assertEqual(inspect.call_args.args[0], ['readelf', '-p', '.go.buildinfo', '/selected/flatten-ctl'])

    def test_real_bundle_without_mkfs_requires_explicit_go_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {name: elf('x86_64', name) for name in ('sandbox-init', 'flatten-ctl')}
            (root / 'bin').mkdir()
            (root / 'bin/flatten-ctl').write_bytes(files['flatten-ctl'])
            (root / 'bin/sandbox-runtime.bundle').write_bytes(runtime(root, 'x86_64', files, without_mkfs=True))
            with patch.object(subject, 'runtime_uses_go_erofs', return_value=False):
                with self.assertRaises(subprocess.SubprocessError):
                    subject.runtime_payloads(root, 'x86_64')
            with patch.object(subject, 'runtime_uses_go_erofs', return_value=True):
                actual = subject.runtime_payloads(root, 'x86_64')
            self.assertEqual(set(actual), {'init', 'envd', 'flatten-ctl'})
            self.assertEqual(actual['flatten-ctl'], hashlib.sha256(files['flatten-ctl']).hexdigest())


class SourceTagContracts(unittest.TestCase):
    def test_new_plan_requires_contract_and_exact_admitted_helper_tag(self):
        import copy
        contract = helper_contract(sha='d' * 40, framework='d' * 40)
        plan = {'schema': 3, 'mode': 'source', 'framework_sha': 'a' * 40,
                'baseline': {}, 'case_files': CASES, 'owners': ['accelerator'],
                'test_overlays': list(subject.OWNERS), 'test_revisions': test_revisions(),
                'helper_contract': contract,
                'run_inputs': {owner: copy.deepcopy(row['source']) for owner, row in contract['owners'].items()},
                'lanes': {arch: {'products': [], 'performance': [],
                                'selection': selection(['accelerator'], arch)} for arch in subject.ARCHES}}
        subject.check_plan(plan)
        missing = copy.deepcopy(plan)
        del missing['helper_contract']
        with self.assertRaisesRegex(ValueError, 'lacks its helper contract'):
            subject.check_plan(missing)
        for field, value in [('tag', 'v9.9.9'), ('tree', 'e' * 40)]:
            changed = copy.deepcopy(plan)
            changed['helper_contract']['owners']['connector']['source'][field] = value
            with self.assertRaisesRegex(ValueError, 'not admitted in fixed inputs'):
                subject.check_plan(changed)

    def setUp(self):
        spec = importlib.util.spec_from_file_location('source_resolver', Path(__file__).with_name('resolve-artifacts.py'))
        self.resolver = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.resolver)
        self.baseline = {'units': {unit: {'sha': 'c' * 40} for unit in subject.UNITS},
                         'test_revisions': test_revisions('b' * 40)}

    def test_tests_derive_from_owner_units_without_reading_legacy_test_sources(self):
        with patch.object(self.resolver, 'source_text', side_effect=AssertionError('no independent source retrieval')):
            result = self.resolver.source_test_revisions(self.baseline, None, 'd' * 40, 'main')
        for owner in subject.OWNERS:
            self.assertEqual(result[owner]['sha'], ('d' if owner == 'platform' else 'c') * 40)
        self.assertEqual(self.baseline['test_revisions']['orchestrator']['sha'], 'b' * 40)

    def test_platform_candidate_retains_admitted_identity_without_mutating_history(self):
        before = copy.deepcopy(self.baseline)
        result = self.resolver.source_test_revisions(self.baseline, {'candidate_sha': 'e' * 40}, 'd' * 40, 'main')
        self.assertEqual(result['platform']['sha'], 'e' * 40)
        self.assertEqual(self.baseline, before)

    def test_missing_owner_unit_cannot_fall_back_to_legacy_test_pin(self):
        del self.baseline['units']['orchestrator']
        with self.assertRaises(KeyError):
            self.resolver.source_test_revisions(self.baseline, None, 'd' * 40, 'main')


class ReleasedCaseLayout(unittest.TestCase):
    def test_platform_user_material_and_historical_docs_keep_ownership(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = root / 'platform.tar.gz'
            files = {'guide/connector/README.md': b'# User guide\n',
                     'guide/licenses/connector/LICENSE': b'Legal text\n',
                     'workbench/workbench': b'#!/usr/bin/python3\n',
                     'docs/connector.md': b'# Historical guide\n'}
            archive(payload, files)
            seen = {}
            subject.unpack(payload, root / 'release', 'platform', seen)
            for name, content in files.items():
                self.assertEqual((root / 'release' / name).read_bytes(), content)
                self.assertEqual(seen[name], 'platform')
            with self.assertRaisesRegex(ValueError, 'conflicting archive ownership'):
                subject.unpack(payload, root / 'release', 'platform', seen)
            archive(payload, {'bin/node': b'not a platform product'})
            with self.assertRaisesRegex(ValueError, 'platform cannot own'):
                subject.unpack(payload, root / 'release', 'platform', {})

    def test_prepare_retains_guides_but_rejects_owner_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            stage = Path(directory)
            root = stage / 'test/e2e'
            case = root / 'cases/storage.fixture.sh'
            case.parent.mkdir(parents=True)
            case.write_text('exit 0\n')
            guide = root / 'accelerator/README.md'
            guide.parent.mkdir()
            guide.write_text('# Prepared E2E\n')
            files = {owner: [] for owner in subject.OWNERS}
            files['accelerator'] = [case.name]
            self.assertEqual(subject.normalize_e2e_cases(stage, files, from_owners=False),
                             {case.name: 'accelerator'})
            self.assertEqual(guide.read_text(), '# Prepared E2E\n')
            for name, mode in [('accelerator/run_all.sh', 0o755),
                               ('accelerator/cases/storage.fixture.sh', 0o644),
                               ('accelerator/execute.md', 0o755),
                               ('unknown/README.md', 0o644)]:
                with self.subTest(name=name):
                    path = root / name
                    path.parent.mkdir(exist_ok=True)
                    path.write_text('content\n')
                    path.chmod(mode)
                    with self.assertRaisesRegex(ValueError, 'superseded owner'):
                        subject.normalize_e2e_cases(stage, files, from_owners=False)
                    path.unlink()
                    if path.parent != guide.parent:
                        path.parent.rmdir()


class ArtifactBuildContracts(unittest.TestCase):
    def test_helper_checkout_uses_test_pin_and_preserves_product_source(self):
        spec = importlib.util.spec_from_file_location("builder", Path(__file__).with_name("build-artifacts.py"))
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repository = root / "repository"
            repository.mkdir()
            def git(*args):
                return subprocess.check_output(["git", "-C", str(repository), *args])
            git("init", "-q")
            git("config", "user.name", "test-pin-fixture")
            git("config", "user.email", "test-pin@example.invalid")
            (repository / "cmd").mkdir()
            (repository / "cmd/product").write_bytes(b"unchanged product input")
            (repository / "go.mod").write_text("module proxy-helper-fixture\n\ngo 1.26.1\n")
            test = repository / "cmd/custom-proxy/main.go"
            test.parent.mkdir(parents=True)
            test.write_text('package main\nimport "fmt"\n'
                            'func main() { fmt.Println("old helper") }\n')
            script = repository / "scripts/ci-e2e-build.sh"
            script.parent.mkdir()
            script.write_text('cd "$(dirname "$0")/.."; GOWORK=off go build -o "$3/custom-proxy" ./cmd/custom-proxy\n')
            git("add", ".")
            git("commit", "-qm", "product and old helper")
            product = git("rev-parse", "HEAD").decode().strip()
            test.write_text(test.read_text().replace("old helper", "pinned helper"))
            git("add", ".")
            git("commit", "-qm", "helper-only change")
            pin = git("rev-parse", "HEAD").decode().strip()
            def checkout(name, sha, destination):
                destination.mkdir()
                if name == "kuasar-sandbox/orchestrator":
                    with tarfile.open(fileobj=io.BytesIO(git("archive", sha))) as tree:
                        tree.extractall(destination, filter="data")
            for rebuild in (False, True):
                plan = {"sources": test_revisions(product), "test_revisions": test_revisions(product),
                        "mode": "source", "test_overlays": list(subject.OWNERS), "product_sources":
                        {"node-ctl": {"kuasar-sandbox/orchestrator": product}} if rebuild else {},
                        "lanes": {"x86_64": {"selection": selection(["orchestrator"], "x86_64")}}}
                plan['helper_contract'] = helper_contract(sha=product, framework=product)
                plan['helper_contract']['owners']['orchestrator']['source']['sha'] = pin
                plan["test_revisions"]["orchestrator"]["sha"] = pin
                sources = root / str(rebuild)
                with patch.object(builder.source_inputs, "copy_run_inputs", side_effect=restore_using(checkout)):
                    builder.materialize(plan, "x86_64", sources)
                    helper = builder.helper_sources(plan, "x86_64", sources)
                self.assertEqual(plan["sources"]["orchestrator"]["sha"], product)
                self.assertEqual((sources / "orchestrator/cmd/product").read_bytes(), b"unchanged product input")
                self.assertEqual(helper, sources / 'test-helpers')
                output = root / ("helper-" + str(rebuild))
                output.mkdir()
                subprocess.run(["bash", str(helper / "orchestrator/scripts/ci-e2e-build.sh"),
                                "fixtures", "x86_64", str(output)], check=True)
                result = subprocess.check_output([str(output / "custom-proxy")], text=True)
                self.assertEqual(result, "pinned helper\n")
                if rebuild:
                    self.assertIn("old helper", (sources / "orchestrator/cmd/custom-proxy/main.go").read_text())

    def test_build_launches_nonexecutable_framework_helper_and_preserves_failure(self):
        spec = importlib.util.spec_from_file_location("builder", Path(__file__).with_name("build-artifacts.py"))
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        plan = {"schema": 2, "mode": "source", "case_files": CASES, "framework_sha": "a" * 40, "owners": ["platform"],
                "baseline": {"delivery": "historical"},
                "test_overlays": list(subject.OWNERS), "product_sources": {}, "test_revisions": test_revisions(),
                "sources": test_revisions(),
                "lanes": {arch: {"products": [], "performance": ["working-set-smoke"] if arch == "x86_64" else [], "selection": selection(["platform"], arch)}
                          for arch in subject.ARCHES}}
        plan['helper_contract'] = helper_contract(sha='d'*40, framework='d'*40)
        plan['run_inputs'] = {owner: row['source'] for owner, row in plan['helper_contract']['owners'].items()}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            helper = root / "ci/hosted/exact-assets-tools.sh"
            helper.parent.mkdir(parents=True)
            (root / "test/e2e/lib").mkdir(parents=True)
            (root / "test/e2e/e2e").write_text("#!/usr/bin/env python3\n")
            (root / "test/e2e/e2e").chmod(0o755)
            (root / "test/e2e/lib/common.sh").write_text("#!/usr/bin/env bash\n")
            helper.write_text('#!/usr/bin/env bash\n'
                              'printf "%s\\n" "$TARGET_ARCH" > "$KUASAR_E2E_TOOL_OUTPUT/invoked"\n'
                              'exit 23\n')
            helper.chmod(0o644)  # Match the framework script's Git mode.
            for owner, names in CASES.items():
                for name in names:
                    case = root / "test/e2e" / ("platform/cases" if owner == "platform" else "cases") / name
                    case.parent.mkdir(parents=True, exist_ok=True)
                    case.write_text("exit 0\n")
            output = root / "build-output"
            credentials = {key: "" for key in ("GH_TOKEN", "GITHUB_TOKEN", "CALLER_TOKEN", "KUASAR_CI_APP_PRIVATE_KEY")}
            def owner_build(sources, arch, destination, helpers, environment, contract):
                self.assertEqual(contract, plan['helper_contract'])
                self.assertEqual(helpers, subject.planned_helpers(plan['lanes'][arch]['selection'], contract))
                destination.mkdir()
                subprocess.run(['bash', str(helper)], check=True,
                               env=dict(environment, TARGET_ARCH=arch, KUASAR_E2E_TOOL_OUTPUT=str(destination)))
            with patch.object(builder, "ROOT", root), patch.object(builder.build_helpers, "ROOT", root), \
                 patch.object(builder.build_demo_wheels, "build"), \
                 patch.object(builder.build_helpers, "build", side_effect=owner_build), \
                 patch.object(builder, "materialize"), patch.object(builder, "configure_workspace"), \
                 patch.object(builder, "test_source", return_value=root), patch.object(builder, "helper_sources", return_value=root), \
                 patch.object(builder.platform, "machine", return_value="x86_64"), \
                 patch.object(builder.subprocess, "check_output", return_value=("a" * 40 + "\n")), \
                 patch.dict(os.environ, credentials):
                with self.assertRaises(subprocess.CalledProcessError) as failure:
                    builder.build(plan, "x86_64", root / "assets", root / "sources", output)
            self.assertEqual(failure.exception.returncode, 23)
            self.assertEqual((output / "helpers/invoked").read_text(), "x86_64\n")
            self.assertFalse((output / "outputs.json").exists())


class ArtifactExecutionContracts(unittest.TestCase):
    def setUp(self):
        def load(name, file):
            spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        self.executor = load('executor', 'run-artifact-tests.py')
        self.performance = load('performance', 'run-artifact-performance.py')
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'prepared'
        (self.root / 'bin').mkdir(parents=True)
        source = Path(__file__).resolve().parents[2] / 'test/e2e'
        shutil.copytree(source / 'lib', self.root / 'test/e2e/lib')
        # Selected cases load the same sealed platform helpers as real workspaces.
        platform_helpers = self.root / 'test/e2e/lib/platform'
        platform_helpers.mkdir()
        for name in ('failure-diagnostics.sh', 'failure_diagnostics.py'):
            shutil.copy2(source / 'platform/lib' / name, platform_helpers / name)
        shutil.copy2(source / 'e2e', self.root / 'test/e2e/e2e')
        spec = importlib.util.spec_from_file_location('prepared_inputs', source / 'lib/workspace.py')
        self.inputs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.inputs)
        self.case = 'storage.fixture.sh'
        script = self.root / 'test/e2e/cases' / self.case
        script.parent.mkdir()
        self.marker = self.root.parent / 'scratch-marker'
        script.write_text('set -eu\nprintf "%s" "$TMPDIR" > "' + str(self.marker) + '"\n'
                          'install -d -m 700 "$TMPDIR/owned"\ntouch "$TMPDIR/owned/state"\n')
        self.arch = os.uname().machine
        self.plan = {'schema': 2, 'lanes': {arch: {'performance': []} for arch in subject.ARCHES}, 'test_revisions': test_revisions()}
        self.provenance = {'helper_contract': helper_contract(sha='d'*40, framework='d'*40, names=()), 'arch': self.arch, 'selection': {'cases': [self.case]}, 'helpers': {},
                           'embedded': {'init': 'a' * 64}, 'test_revisions': test_revisions(),
                           'prepared_cases': [self.case]}
        self.result = self.root.parent / 'result.json'
        self.addCleanup(self.remove_scratch)

    def remove_scratch(self):
        if self.marker.exists():
            state = Path(self.marker.read_text()).parent
            self.assertEqual(state.parent, Path(os.environ.get('TMPDIR', '/var/tmp')).resolve())
            self.assertTrue(state.name.startswith('ki-'))
            privilege = [] if os.geteuid() == 0 else ['sudo', '-n']
            subprocess.run([*privilege, 'rm', '-rf', '--', str(state)], check=True)

    def execute(self, shard=None, performance=False, **options):
        shard = shard or self.provenance['selection']['cases'][0].split('.')[0]
        arch = 'x86_64' if performance else self.arch
        self.provenance['arch'] = arch
        self.plan['lanes'][arch]['selection'] = self.provenance['selection']
        self.inputs.seal(self.root, self.provenance)
        credentials = {key: '' for key in ('GH_TOKEN', 'GITHUB_TOKEN', 'CALLER_TOKEN', 'KUASAR_CI_APP_PRIVATE_KEY')}
        credentials.update(getattr(self, 'sequence_environment', {}))
        with patch.object(self.executor.artifacts, 'verify_workspace', return_value=self.provenance), \
             patch.object(self.executor.platform, 'machine', return_value=arch), patch.dict(os.environ, credentials):
            if performance:
                return self.performance.execute(self.plan, arch, self.root, self.result)
            return self.executor.execute(self.plan, arch, shard, self.root, self.result, **options)

    def case_sequence(self, first_exit='exit 0', suite='snapshot'):
        self.case = suite + '.fixture.sh'
        names = [self.case, suite + '.second.sh']
        self.sequence_environment = {'PATH': self.image(labels=('python', 'busybox'))} if suite == 'snapshot' else {}
        self.provenance['selection']['cases'] = self.provenance['prepared_cases'] = names
        (self.root / 'test/e2e/cases' / names[0]).write_text(
            'set -eu\nprintf "%s" "$TMPDIR" > "' + str(self.marker) + '"\n'
            'for path in "$WORK/disk" "$OUT/ram.bin" "$TMPDIR/temporary" "$E2E_TEMPLATE_CACHE_DIR/template"; do\n'
            '  dd if=/dev/zero of="$path" bs=1048576 count=1 status=none\n'
            'done\necho first-case-diagnostic >&2\n' + first_exit + '\n')
        (self.root / 'test/e2e/cases' / names[1]).write_text(
            'set -eu\nprevious=$(cat "' + str(self.marker) + '")\n'
            '[ ! -e "$(dirname "$previous")" ] || exit 75\n'
            '[ ! -e "$E2E_TEMPLATE_CACHE_DIR/template" ]\n')
        return names

    def test_complete_case_state_is_reclaimed_before_next_case(self):
        names = self.case_sequence()
        unrelated = self.root.parent / 'unrelated'
        unrelated.write_text('do not remove')
        result = self.execute()
        self.assertEqual(result['conclusion'], 'success')
        self.assertEqual(result['cases'], names)
        self.assertEqual([row['case'] for row in result['timings']], names)
        self.assertEqual([row['exit_code'] for row in result['timings']], [0, 0])
        self.assertFalse(Path(self.marker.read_text()).parent.exists())
        self.assertEqual(unrelated.read_text(), 'do not remove')
        self.assertFalse((self.result.parent / 'case-diagnostics').exists())
        self.inputs.verify(self.root)

    def test_failed_logs_survive_scratch_cleanup_and_the_outer_artifact_export(self):
        names = self.case_sequence()
        first = self.root / 'test/e2e/cases' / names[0]
        first.write_text('set -eu\nprintf "%s" "$TMPDIR" > "' + str(self.marker) + '"\n'
            'echo "cache: bind address already in use" > "$OUT/cache.log"\n'
            'echo "store: serving" > "$OUT/store.log"\n'
            'truncate -s 1073741824 "$OUT/ram.bin"\n'
            'printf "mode: tiered\\nlisten: 127.0.0.1:12345\\nhealth_listen: 127.0.0.1:12345\\n'
            'password: never-export-this-secret\\nrocks: {path: /private/secret, mem_ratio: 0.1}\\n" > "$WORK/cache.yaml"\n'
            'echo "manifest: {key: never-export-this-secret}" > "$WORK/manifest.yaml"\n'
            'mkdir "$OUT/../snapshot.not-run.sh"\n'
            'echo not-executed > "$OUT/../snapshot.not-run.sh/cache.log"\nexit 23\n')
        second = self.root / 'test/e2e/cases' / names[1]
        second.write_text(second.read_text() + 'echo successful-case > "$OUT/cache.log"\n')
        with self.assertRaisesRegex(ValueError, 'public runner reported failure'):
            self.execute()
        result = json.loads(self.result.read_text())
        self.assertEqual([row['exit_code'] for row in result['timings']], [23, 0])
        self.assertFalse(Path(self.marker.read_text()).parent.exists())
        retained = self.result.parent / 'case-diagnostics'
        self.assertEqual({p.name for p in retained.iterdir()}, {'index.json', names[0]})
        summary = json.loads((retained / 'index.json').read_text())
        self.assertEqual(summary['cases'][0]['exit_code'], 23)
        scalars = summary['cases'][0]['configs']['cache.yaml']['literal_scalars']
        self.assertIn({'key': 'listen', 'value': '127.0.0.1:12345'}, scalars)
        self.assertIn({'key': 'health_listen', 'value': '127.0.0.1:12345'}, scalars)
        self.assertNotIn('never-export', (retained / 'index.json').read_text())
        self.assertNotIn('/private/secret', (retained / 'index.json').read_text())
        self.assertEqual({p.name for p in (retained / names[0]).iterdir()}, {'cache.log', 'store.log'})

        spec = importlib.util.spec_from_file_location('retained_group', Path(__file__).with_name('run-capability-group.py'))
        group = importlib.util.module_from_spec(spec); spec.loader.exec_module(group)
        task = self.result.parent / 'host-task'
        state = group.instance(task); state.mkdir(parents=True)
        (state / 'instance.json').write_text('{}')
        output = state / 'output'; output.mkdir()
        shutil.move(retained, output / 'case-diagnostics')
        (output / 'result.json').write_bytes(self.result.read_bytes())
        artifact = self.result.parent / 'upload'
        group.diagnostics(task, artifact)
        shutil.rmtree(task)  # The workflow can now delete only its owned state.
        self.assertFalse(task.exists())
        exported = artifact / 'case-diagnostics'
        self.assertEqual((exported / names[0] / 'cache.log').read_text(), 'cache: bind address already in use\n')
        self.assertEqual(json.loads((exported / 'index.json').read_text())['cases'][0]['exit_code'], 23)
        self.inputs.verify(self.root)

    def test_diagnostic_write_failure_cannot_hide_the_case_exit_or_prevent_scratch_cleanup(self):
        self.case_sequence('exit 23')
        with patch.object(self.executor, 'diagnostic_write', side_effect=PermissionError('private-output-secret')), \
                self.assertRaisesRegex(ValueError, 'public runner reported failure'):
            self.execute()
        result = json.loads(self.result.read_text())
        self.assertEqual([row['exit_code'] for row in result['timings']], [23, 0])
        self.assertEqual(result['diagnostic_errors'], {'PermissionError': 1})
        self.assertNotIn('private-output-secret', self.result.read_text())
        self.assertFalse(Path(self.marker.read_text()).parent.exists())

    def test_failed_and_timed_out_cases_keep_diagnostics_and_do_not_poison_next_case(self):
        original_run = subprocess.run
        for command, code in [('exit 23', 23), ('timeout 0.05 sleep 10', 124)]:
            with self.subTest(code=code):
                names = self.case_sequence(command)
                output = []
                def run(args, **kwargs):
                    if str(self.root / 'test/e2e/e2e') in args:
                        completed = original_run(args, **kwargs, capture_output=True, text=True)
                        output.append(completed.stdout + completed.stderr)
                        return completed
                    return original_run(args, **kwargs)
                with patch.object(self.executor.subprocess, 'run', side_effect=run), \
                     self.assertRaisesRegex(ValueError, 'public runner reported failure'):
                    self.execute()
                result = json.loads(self.result.read_text())
                self.assertEqual(result['conclusion'], 'failure')
                self.assertEqual([row['case'] for row in result['timings']], names)
                self.assertEqual([row['exit_code'] for row in result['timings']], [code, 0])
                self.assertIn('first-case-diagnostic', output[0])
                self.assertIn(f'FAIL {self.case} exit={code}', output[0])
                self.assertFalse(Path(self.marker.read_text()).parent.exists())

    def test_clean_runtime_uses_same_image_and_one_case_per_private_state(self):
        names = self.case_sequence()
        image = 'sha256:' + 'f' * 64
        calls = []
        def clean_command(selected, workspace, state, arguments):
            calls.append((selected, workspace, state, arguments))
            # Exercise real public runner and scratch reclamation; container
            # mount/preflight rules have their own command contract tests.
            return ['python3', '-B', str(workspace / 'test/e2e/e2e'), 'run',
                    '--workdir', str(workspace), '--run-root', str(state / 'cases'),
                    '--out-root', str(state / 'out'), '--result', str(state / 'result.json'), *arguments]
        with patch.object(self.executor.execution, 'clean_command', side_effect=clean_command):
            result = self.execute(clean_image=image)
        self.assertEqual([row[3] for row in calls], [['--arch', self.arch, '--include', case] for case in names])
        self.assertEqual(len({row[2] for row in calls}), 2)
        self.assertTrue(all(row[0] == image and row[1] == self.root and not row[2].exists() for row in calls))
        self.assertEqual(result['environment'], self.executor.execution.runtime_identity(image, verified=True))

    def test_other_suites_keep_one_invocation_and_shared_template_cache(self):
        names = self.case_sequence(suite='storage')
        (self.root / 'test/e2e/cases' / names[1]).write_text(
            'set -eu\n[ "$TMPDIR" = "$(cat "' + str(self.marker) + '")" ]\n'
            '[ -s "$E2E_TEMPLATE_CACHE_DIR/template" ]\n')
        with patch.object(self.executor.subprocess, 'run', wraps=subprocess.run) as run:
            result = self.execute()
        public = [call.args[0] for call in run.call_args_list if str(self.root / 'test/e2e/e2e') in call.args[0]]
        self.assertEqual(len(public), 1)
        self.assertEqual(public[0][-4:], ['--include', names[0], '--include', names[1]])
        self.assertEqual(result['conclusion'], 'success')
        self.assertEqual([row['case'] for row in result['timings']], names)
        self.assertFalse(Path(self.marker.read_text()).parent.exists())

    def test_each_case_report_must_bind_identity_and_complete_timings(self):
        names = self.case_sequence()
        original_run = subprocess.run
        changes = [({'arch': 'wrong'}, 'differs from selected inputs'),
                   ({'cases': names}, 'differs from selected inputs'),
                   ({'provenance_sha256': '0' * 64}, 'differs from selected inputs'),
                   ({'timings': []}, 'execution evidence'),
                   ({'timings': [{'case': names[0], 'exit_code': 0, 'wall_seconds': 0}]}, 'execution evidence')]
        for changeset, error in changes:
            with self.subTest(changeset=changeset):
                def run(command, **kwargs):
                    completed = original_run(command, **kwargs)
                    if str(self.root / 'test/e2e/e2e') in command and command[-1] == names[1]:
                        path = Path(command[command.index('--result') + 1])
                        report = json.loads(path.read_text())
                        path.unlink()  # The public runner may have written as root.
                        path.write_text(json.dumps(report | changeset))
                    return completed
                with patch.object(self.executor.subprocess, 'run', side_effect=run), \
                     self.assertRaisesRegex(ValueError, error):
                    self.execute()
                self.assertEqual(json.loads(self.result.read_text())['conclusion'], 'failure')

    def test_capability_evidence_is_checked_per_case_and_combined_for_shard(self):
        names = self.case_sequence()
        required = {names[0]: ['kvm'], names[1]: ['docker', 'kvm']}
        expected = {'kvm': 'api-12-create-vm', 'docker': 'daemon-connected'}
        self.plan.update(schema=4,
                         case_requirements={'cases': {case: {'requires': value} for case, value in required.items()}},
                         runner_configuration={'sha256': 'a' * 64, 'value': {'profiles': {'fixture': {'executor': 'native'}}}})
        self.plan['lanes'][self.arch]['groups'] = {'snapshot': {
            'cases': names, 'profile': 'fixture', 'runtime': 'native', 'requires': ['docker', 'kvm']}}
        original_run = subprocess.run
        variations = [(expected, None), ({'docker': 'daemon-connected'}, 'case capability'),
                      (expected | {'kvm': 'wrong'}, 'case capability'),
                      (expected | {'netns': 'create-veth-remove'}, 'case capability'),
                      ([], 'case capability')]
        for second, error in variations:
            with self.subTest(second=second):
                def run(command, **kwargs):
                    completed = original_run(command, **kwargs)
                    if str(self.root / 'test/e2e/e2e') in command:
                        path = Path(command[command.index('--result') + 1])
                        report = json.loads(path.read_text())
                        report['capabilities'] = {'kvm': expected['kvm']} if command[-1] == names[0] else second
                        path.unlink()
                        path.write_text(json.dumps(report))
                    return completed
                with patch.object(self.executor.capability_routing, 'runner_identity', return_value={}), \
                     patch.object(self.executor.capability_routing, 'check_runner'), \
                     patch.object(self.executor.subprocess, 'run', side_effect=run):
                    if error:
                        with self.assertRaisesRegex(ValueError, error):
                            self.execute()
                        self.assertEqual(json.loads(self.result.read_text())['conclusion'], 'failure')
                    else:
                        result = self.execute()
                        self.assertEqual(result['capabilities'], expected)
                        self.assertEqual(result['conclusion'], 'success')

    def test_missing_report_or_failed_process_cannot_claim_success(self):
        names = self.case_sequence()
        original_run = subprocess.run
        for missing in (True, False):
            with self.subTest(missing=missing):
                def run(command, **kwargs):
                    completed = original_run(command, **kwargs)
                    if str(self.root / 'test/e2e/e2e') in command and command[-1] == names[1]:
                        if missing:
                            Path(command[command.index('--result') + 1]).unlink()
                        else:
                            completed.returncode = 137
                    return completed
                error = 'execution evidence' if missing else 'shared public runner failed'
                with patch.object(self.executor.subprocess, 'run', side_effect=run), \
                     self.assertRaisesRegex(ValueError, error):
                    self.execute()
                self.assertEqual(json.loads(self.result.read_text())['conclusion'], 'failure')

    def image(self, *, identity=None, architecture=None, labels=('python',)):
        expected_arch = {'x86_64': 'amd64', 'aarch64': 'arm64'}[self.arch]
        architecture = architecture or expected_arch
        archive = self.root / 'image.tar'
        archive.write_bytes(b'prepared image')
        expected = 'sha256:' + 'b' * 64
        self.provenance['images'] = {label: {'archive': archive.name, 'sha256': subject.digest(archive),
                                               'image_id': expected, 'platform': 'linux/' + expected_arch}
                                     for label in labels}
        binary = self.root.parent / 'host-bin'
        binary.mkdir(exist_ok=True)
        record = [{'Id': identity or expected, 'Os': 'linux', 'Architecture': architecture}]
        docker = binary / 'docker'
        docker.write_text('#!/usr/bin/env python3\nimport sys\n'
                          'if sys.argv[1:3] == ["image", "inspect"]: print(' + repr(json.dumps(record)) + ')\n')
        docker.chmod(0o755)
        return str(binary) + os.pathsep + os.environ['PATH']

    def test_orchestrator_receives_prepared_proxy_helper_and_selected_products(self):
        case = 'orchestrator.proxy.sh'
        (self.root / 'test/e2e/cases' / case).write_text(
            'set -eu\n[ "$CUSTOM_PROXY_BIN" = "$(dirname "$BIN")/fixtures/bin/custom-proxy" ]\n')
        self.provenance['selection']['cases'] = self.provenance['prepared_cases'] = [case]
        self.provenance['helpers'] = {'custom-proxy': {}}
        self.provenance['helper_contract'] = helper_contract(names=['custom-proxy'])
        with patch.dict(os.environ, PATH=self.image(labels=('python', 'orchestrator-base', 'orchestrator-execute'))):
            self.assertEqual(self.execute('orchestrator')['conclusion'], 'success')

    def test_staged_case_socket_path_uses_direct_public_runner(self):
        case = 'sandbox.cgroup.sh'
        (self.root / 'test/e2e/cases' / case).write_text(
            'set -eu\npython3 - "$WORK" <<\'PY\'\n'
            'from pathlib import Path\nimport socket, sys\n'
            'path = Path(sys.argv[1]) / "false-shared/runtime/cg-false-shared-10672/uffd.sock"\n'
            'path.parent.mkdir(parents=True)\n'
            'with socket.socket(socket.AF_UNIX) as sock: sock.bind(str(path))\n'
            'PY\n')
        self.provenance['selection']['cases'] = self.provenance['prepared_cases'] = [case]
        self.plan['mode'] = 'exact-assets'
        with patch.dict(os.environ, PATH=self.image(labels=('python', 'busybox'))):
            result = self.execute('sandbox')
        self.assertEqual(result['conclusion'], 'success')
        self.assertEqual(result['cases'], [case])

    def test_working_set_passes_runtime_ids_only_to_supporting_runners(self):
        self.plan['sources'] = test_revisions('c' * 40)
        self.plan['lanes']['x86_64']['performance'] = ['working-set-smoke']
        perf = self.root / 'test/perf'
        perf.mkdir()
        (perf / 'working-set-netns.sh').write_text('test "$E2E_IMAGE" = "$EXPECTED_IMAGE"\n')
        inputs = self.root / 'test/e2e/lib/workspace.py'
        for result, arguments, value, expected in (
                ("{'python': 'manifest'}", ', runtime_ids', "runtime_ids['python']", 'manifest'),
                ('None', '', "'config'", 'config')):
            with self.subTest(expected=expected), patch.dict(os.environ, EXPECTED_IMAGE=expected):
                inputs.write_text(f'def load_images(root, provenance, env, cases): return {result}\n'
                                  f'def case_environment(root, provenance, case{arguments}):\n'
                                  f'    return dict(E2E_IMAGE={value})\n')
                self.assertEqual(self.execute(performance=True)['conclusion'], 'success')

    def test_working_set_receives_exact_source_manifest_and_preserves_exit(self):
        self.plan['sources'] = test_revisions('c' * 40)
        self.plan['lanes']['x86_64']['performance'] = ['working-set-smoke']
        perf = self.root / 'test/perf'
        perf.mkdir()
        (perf / 'working-set-netns.sh').write_text('exec bash "$@"\n')
        recorded = self.root.parent / 'recorded-revisions.tsv'
        (perf / 'sandbox-perf-working-set.sh').write_text(
            'set -eu\ncp "$KUASAR_REVISION_MANIFEST" "' + str(recorded) + '"\nexit "$TEST_WORKING_SET_EXIT"\n')
        path = self.image(labels=('python', 'busybox', 'node-infra'))
        self.provenance['images']['node-infra']['runtime'] = 'podman'
        podman = self.root.parent / 'host-bin/podman'
        podman.write_text('#!/bin/sh\necho "unselected node-infra image load" >&2\nexit 86\n')
        podman.chmod(0o755)
        for exit_code in (0, 41):
            with self.subTest(exit_code=exit_code), patch.dict(os.environ, PATH=path, TEST_WORKING_SET_EXIT=str(exit_code)):
                if exit_code:
                    with self.assertRaisesRegex(ValueError, 'working-set smoke failed'):
                        self.execute(performance=True)
                else:
                    self.execute(performance=True)
                result = json.loads(self.result.read_text())
                self.assertEqual(result['conclusion'], 'failure' if exit_code else 'success')
                self.assertEqual([item['exit_code'] for item in result['timings']], [exit_code])
                with recorded.open() as manifest:
                    rows = list(csv.DictReader(manifest, delimiter='\t'))
                self.assertEqual(rows, [{'repository': record['repository'], 'requested_ref': record['sha'],
                                         'resolved_sha': record['sha'], 'role': record['role']}
                                        for record in self.plan['sources'].values()])

    def test_privileged_case_state_is_removed_before_success(self):
        result = self.execute()
        self.assertEqual(result['conclusion'], 'success')
        self.assertEqual(result['timings'][0]['exit_code'], 0)
        self.assertFalse(Path(self.marker.read_text()).parent.exists())

    def test_cleanup_failure_keeps_result_failed(self):
        self.case_sequence()
        original_run = subprocess.run
        def run(command, **kwargs):
            if command[:5] == ['sudo', '-n', 'rm', '-rf', '--']:
                raise subprocess.CalledProcessError(23, command)
            return original_run(command, **kwargs)
        with patch.object(self.executor.execution.shutil, 'rmtree', side_effect=PermissionError('root-owned state')), \
             patch.object(self.executor.subprocess, 'run', side_effect=run):
            with self.assertRaises(subprocess.CalledProcessError) as failure:
                self.execute()
        self.assertEqual(failure.exception.returncode, 23)
        result = json.loads(self.result.read_text())
        self.assertEqual([row['case'] for row in result['timings']], [self.case])
        self.assertEqual(result['timings'][0]['exit_code'], 0)
        self.assertEqual(result['conclusion'], 'failure')

    def test_loaded_image_identity_and_platform_are_required_before_case_execution(self):
        case = 'basic.demo.sh'
        source = self.root / 'test/e2e/cases' / self.case
        source.with_name(case).write_bytes(source.read_bytes())
        self.provenance['selection']['cases'] = self.provenance['prepared_cases'] = [case]
        for options in ({'architecture': 'arm64' if self.arch == 'x86_64' else 'amd64'}, {'identity': 'sha256:' + 'c' * 64}):
            with self.subTest(options=options), patch.dict(os.environ, PATH=self.image(**options)):
                with self.assertRaisesRegex(ValueError, 'public runner reported failure'):
                    self.execute('basic')
            self.assertEqual(json.loads(self.result.read_text())['timings'], [])
            self.assertEqual(json.loads(self.result.read_text())['conclusion'], 'failure')
            self.assertFalse(self.marker.exists())
        with patch.dict(os.environ, PATH=self.image()):
            self.assertEqual(self.execute('basic')['conclusion'], 'success')

    def test_changed_image_archive_is_rejected_before_docker_load(self):
        case = 'basic.demo.sh'
        source = self.root / 'test/e2e/cases' / self.case
        source.with_name(case).write_bytes(source.read_bytes())
        self.provenance['selection']['cases'] = self.provenance['prepared_cases'] = [case]
        path = self.image()
        self.provenance['images']['python']['sha256'] = '0' * 64
        with patch.dict(os.environ, PATH=path), self.assertRaisesRegex(ValueError, 'public runner reported failure'):
            self.execute('basic')
        self.assertFalse(self.marker.exists())
        self.assertEqual(json.loads(self.result.read_text())['conclusion'], 'failure')

    def test_missing_execution_records_cannot_claim_success(self):
        with self.assertRaisesRegex(ValueError, 'execution evidence'):
            subject.check_timings([], [self.case])
        with self.assertRaisesRegex(ValueError, 'did not pass'):
            subject.check_timings([{'case': self.case, 'exit_code': 1, 'wall_seconds': 0.1}], [self.case])


class KernelChecksumArchiveContracts(unittest.TestCase):
    def test_optional_checksum_is_kernel_owned_metadata_not_a_product(self):
        self.assertNotIn("vmlinux.sha256", subject.PRODUCTS)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = kernel("x86_64")
            checksum = (hashlib.sha256(raw).hexdigest() + "  vmlinux\n").encode()
            payload = root / "kernel.tar.gz"
            archive(payload, {"bin/vmlinux": raw, "bin/vmlinux.sha256": checksum})
            seen = {}
            subject.unpack(payload, root / "out", "vmlinux", seen)
            self.assertEqual(seen["bin/vmlinux.sha256"], "vmlinux")
            self.assertEqual((root / "out/bin/vmlinux.sha256").read_bytes(), checksum)
            # Visit the metadata first: otherwise the existing kernel-owner
            # rejection could hide a regression in the new sidecar rule.
            archive(payload, {"bin/vmlinux.sha256": checksum, "bin/vmlinux": raw})
            for unit in ("runtime", "sandboxer", "platform"):
                with self.subTest(unit=unit), self.assertRaisesRegex(ValueError, "invalid kernel checksum metadata entry"):
                    subject.unpack(payload, root / unit, unit, {})
            archive(payload, {"bin/vmlinux.sha256": checksum})
            with self.assertRaisesRegex(ValueError, "same archive"):
                subject.unpack(payload, root / "orphan", "vmlinux", {})
            archive(payload, {"bin/vmlinux": raw, "bin/vmlinux.sha256": checksum + b"extra"})
            with self.assertRaisesRegex(ValueError, "checksum metadata"):
                subject.unpack(payload, root / "extra", "vmlinux", {})


class KernelReleaseInputContracts(unittest.TestCase):
    def test_kernel_script_only_changes_remain_candidate_build_inputs(self):
        for path in ("native-deps/deps/common.sh", "native-deps/deps/build-vmlinux.sh",
                     "native-deps/Makefile"):
            with self.subTest(path=path):
                self.assertIn("vmlinux", subject.changed_products({"guest-runtime": [path]}))


class ArtifactContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for tool in ("mkfs.erofs", "fsck.erofs", "dump.erofs"):
            if not shutil.which(tool):
                raise RuntimeError("required trusted host reader is missing: " + tool)
        if not os.environ.get("KUASAR_RUNTIME_READER"):
            raise RuntimeError("KUASAR_RUNTIME_READER must select the existing pinned Runtime verifier")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.assets = self.root / "assets"
        self.assets.mkdir()
        self.plan = {
            "schema": 2, "mode": "source", "case_files": CASES, "framework_sha": "a" * 40, "owners": ["accelerator"],
            "baseline": {"version": "release-v1.2.3", "sha": "b" * 40, "units": {
                unit: {"version": (unit + "-" if unit in ("runtime", "vmlinux") else "") + "v1.2.3",
                       "sha": "c" * 40} for unit in subject.UNITS}, "assets": []},
            "lanes": {arch: {"products": ["manifest-ctl"], "performance": [], "selection": selection(["accelerator"], arch)}
                      for arch in subject.ARCHES},
            "test_overlays": list(subject.OWNERS),
            "test_revisions": test_revisions(),
            "product_sources": {"manifest-ctl": {"accelerator": "e" * 40}},
        }
        self.plan['helper_contract'] = helper_contract(sha='d'*40, framework='d'*40)
        self.plan['run_inputs'] = {owner: row['source'] for owner, row in self.plan['helper_contract']['owners'].items()}
        self.files = {}
        for arch in subject.ARCHES:
            files = {name: elf(arch, name) for name in subject.PRODUCTS if name != "connector-vpp"}
            files["vmlinux"] = kernel(arch)
            files["sandbox-runtime.bundle"] = runtime(self.root, arch, files)
            self.files[arch] = files
            for unit, selected in self.plan["baseline"]["units"].items():
                name = subject.archive_name(unit, selected["version"], arch)
                record = archive(self.assets / name, {"bin/" + name: data for name, data in files.items()
                                                      if subject.PRODUCTS[name] == unit})
                self.plan["baseline"]["assets"].append(record)
        tests = {f"test/e2e/{owner}/run_all.sh": b"#!/bin/sh\nexit 0\n" for owner in subject.OWNERS}
        tests["test/e2e/accelerator/lib/removed-helper.py"] = b"old helper"
        self.plan["baseline"]["assets"].append(archive(self.assets / "platform-release-v1.2.3.tar.gz", tests))

    def workbench_stage(self):
        """Identity fixtures for binding only; no image execution is simulated."""
        version, sha = self.plan['baseline']['version'], self.plan['baseline']['sha']
        (self.root / 'workbench').mkdir()
        receipts = {}
        for index, arch in enumerate(subject.ARCHES, 1):
            name = f'workbench-{arch}-{version.removeprefix("release-")}.tar.gz'
            path = self.assets / name
            path.write_bytes(('unit-test image identity ' + arch).encode())
            receipts[arch] = {'arch': arch, 'aggregate_version': version, 'source_revision': sha,
                'archive': name, 'sha256': subject.digest(path), 'size': path.stat().st_size,
                'image_id': 'sha256:' + str(index) * 64}
            (self.root / 'workbench' / f'workbench-{arch}.json').write_text(json.dumps(receipts[arch]))
        self.plan['baseline'].update(delivery='workbench-v1', staged=True, assets=[
            {'name': path.name, 'size': path.stat().st_size, 'digest': 'sha256:' + subject.digest(path)}
            for path in sorted(self.assets.iterdir())])
        self.plan.update(mode='exact-assets', case_files=WORKBENCH_CASES, owners=['platform'], test_overlays=[], product_sources={})
        for arch in subject.ARCHES:
            self.plan['lanes'][arch] = {'products': [], 'performance': [],
                'selection': subject.suite_selection(['platform'], arch, WORKBENCH_CASES)}
        return receipts

    def delta(self, arch="x86_64"):
        for owner, row in self.plan['helper_contract']['owners'].items():
            row['source']['sha'] = self.plan['test_revisions'][owner]['sha']
        root = self.root / f"delta-{arch}"
        (root / "bin").mkdir(parents=True)
        records = {}
        for name in self.plan["lanes"][arch]["products"]:
            path = root / "bin" / name
            path.write_bytes(elf(arch, "candidate " + name))
            path.chmod(0o755)
            records[name] = {"sha256": subject.digest(path), "sources": self.plan["product_sources"][name]}
        test_records = {}
        for owner, names in self.plan["case_files"].items():
            source = root / subject.test_overlay_root(owner)
            for name in names:
                case = source / subject.overlay_case_path(owner, name)
                case.parent.mkdir(parents=True, exist_ok=True)
                case.write_text("#!/bin/sh\nexit 0\n")
            lib = source / ("e2e/lib" if owner == "platform" else "lib")
            lib.mkdir(parents=True)
            (lib / "new-helper.py").write_text("new helper")
            if owner == "platform":
                runner = Path(__file__).resolve().parents[2] / "test/e2e"
                shutil.copy2(runner / "e2e", source / "e2e/e2e")
                shutil.copy2(runner / "lib/workspace.py", lib / "workspace.py")
                shutil.copy2(runner / "lib/demo_wheels.py", lib / "demo_wheels.py")
                shutil.copy2(runner / "lib/helper_contract.py", lib / "helper_contract.py")
                for name in ('capabilities.py', 'capability_probe.py'):
                    shutil.copy2(runner / 'lib' / name, lib / name)
                shutil.copy2(runner / "lib/common.sh", lib / "common.sh")
            test_records[owner] = subject.tree_files(source)
        self.metadata = {"plan_id": subject.identity(self.plan), "arch": arch, "products": records,
                         "test_revisions": self.plan["test_revisions"],
                         "helper_contract_sha256": subject.identity(self.plan["helper_contract"]),
                         "tests": test_records, "helpers": {}, "build_context": {"host": "x86_64"}}
        (root / "outputs.json").write_text(json.dumps(self.metadata))
        return root

    def compose(self, arch="x86_64", delta=None):
        return subject.compose(self.plan, arch, self.assets, delta or self.delta(arch), self.root / "workspaces" / arch)

    def runtime_archive_without_outer_mkfs(self, arch, *, go_generator):
        files = dict(self.files[arch])
        del files["mkfs.erofs"]
        if go_generator:
            source = self.root / ("go-runtime-" + arch)
            source.mkdir()
            files["sandbox-runtime.bundle"] = runtime(source, arch, files, without_mkfs=True)
        name = subject.archive_name("runtime", self.plan["baseline"]["units"]["runtime"]["version"], arch)
        record = archive(self.assets / name, {"bin/" + key: data for key, data in files.items()
                                             if subject.PRODUCTS[key] == "runtime"})
        next(item for item in self.plan["baseline"]["assets"] if item["name"] == name).update(record)

    def test_native_vpp_candidate_composes_and_seals_the_flat_directory(self):
        native = subject.egress_native_module()
        self.plan['product_sources']['connector-vpp'] = {'connector': 'e' * 40}
        for arch in subject.ARCHES:
            self.plan['lanes'][arch]['products'] = sorted([*self.plan['lanes'][arch]['products'], 'connector-vpp'])
        for arch in subject.ARCHES:
            with self.subTest(arch=arch):
                delta = self.delta(arch)
                rows = native_egress_files(arch)
                for name, (data, mode) in rows.items():
                    path = delta / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                    path.chmod(mode)
                self.metadata['products']['connector-vpp']['sha256'] = subject.digest(delta / 'bin/connector-vpp')
                self.metadata['egress_native'] = {'files': native.validate(delta, arch),
                                                 'sources': self.plan['product_sources']['connector-vpp']}
                (delta / 'outputs.json').write_text(json.dumps(self.metadata))
                result = self.compose(arch, delta)
                self.assertTrue(set(rows) <= set(result['files']))
                prepared = self.root / 'workspaces' / arch
                self.assertEqual(native.validate(prepared, arch), native.validate(delta, arch))
                subject.verify_workspace(prepared, self.plan, arch)

    def test_native_cluster_candidate_composes_and_seals_all_attachments(self):
        native = subject.cluster_native_module()
        lock, fixtures = native_cluster_fixtures()
        self.plan['product_sources']['cluster-ctl'] = {'orchestrator': 'e' * 40}
        for arch in subject.ARCHES:
            self.plan['lanes'][arch]['products'] = sorted([*self.plan['lanes'][arch]['products'], 'cluster-ctl'])
        with patch.object(native, 'LOCK', lock), patch.object(native, 'inspect_elf', side_effect=native_cluster_elf_record):
            for arch in subject.ARCHES:
                with self.subTest(arch=arch):
                    delta = self.delta(arch)
                    for name, (data, mode) in fixtures[arch].items():
                        target = delta / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(data)
                        target.chmod(mode)
                    self.metadata['products']['cluster-ctl']['sha256'] = subject.digest(delta / native.PROGRAM)
                    self.metadata['cluster_native'] = {'files': native.validate(delta, arch),
                        'sources': self.plan['product_sources']['cluster-ctl']}
                    (delta / 'outputs.json').write_text(json.dumps(self.metadata))
                    provenance = self.compose(arch, delta)
                    work = self.root / 'workspaces' / arch
                    for name, record in lock['architectures'][arch]['files'].items():
                        self.assertEqual(provenance['files'][name], record['sha256'])
                        self.assertEqual(provenance['modes'][name], record['mode'])
                    self.assertNotIn('run-cluster-ctl', provenance['products'])
                    subject.verify_workspace(work, self.plan, arch)
                    (work / 'lib/cluster-ctl/libfdb_c.so').write_bytes(b'changed')
                    with self.assertRaisesRegex(ValueError, 'changed after composition'):
                        subject.verify_workspace(work, self.plan, arch)

    def test_legacy_cluster_candidate_removes_the_whole_previous_native_closure(self):
        native = subject.cluster_native_module()
        lock, fixtures = native_cluster_fixtures()
        arch = 'x86_64'
        name = subject.archive_name('orchestrator', self.plan['baseline']['units']['orchestrator']['version'], arch)
        rows = {**{f'bin/{name}': (data, 0o755) for name, data in self.files[arch].items()
                   if subject.PRODUCTS[name] == 'orchestrator'}, **fixtures[arch]}
        with tarfile.open(self.assets / name, 'w:gz') as output:
            for path, (data, mode) in rows.items():
                entry = tarfile.TarInfo(path)
                entry.size, entry.mode = len(data), mode
                output.addfile(entry, io.BytesIO(data))
        next(row for row in self.plan['baseline']['assets'] if row['name'] == name).update(
            size=(self.assets / name).stat().st_size, digest='sha256:' + subject.digest(self.assets / name))
        self.plan['product_sources']['cluster-ctl'] = {'orchestrator': 'e' * 40}
        self.plan['lanes'][arch]['products'] = sorted([*self.plan['lanes'][arch]['products'], 'cluster-ctl'])
        with patch.object(native, 'LOCK', lock), patch.object(native, 'inspect_elf', side_effect=native_cluster_elf_record):
            result = self.compose(arch)
        self.assertFalse(set(lock['architectures'][arch]['files']) & set(result['files']))
        self.assertEqual(result['products']['cluster-ctl']['sha256'], self.metadata['products']['cluster-ctl']['sha256'])

    def test_go_runtime_composes_without_a_native_product(self):
        for arch in subject.ARCHES:
            with self.subTest(arch=arch):
                self.runtime_archive_without_outer_mkfs(arch, go_generator=True)
                with patch.object(subject, 'runtime_uses_go_erofs', return_value=True):
                    result = self.compose(arch)
                self.assertNotIn('mkfs.erofs', result['products'])
                self.assertNotIn('mkfs.erofs', result['selection']['required_products'])
                self.assertEqual(set(result['embedded']), {'init', 'envd', 'flatten-ctl'})
                self.assertFalse((self.root / 'workspaces' / arch / 'bin/mkfs.erofs').exists())
                subject.verify_workspace(self.root / 'workspaces' / arch, self.plan, arch)

    def test_legacy_runtime_still_requires_its_outer_native_product(self):
        self.runtime_archive_without_outer_mkfs('x86_64', go_generator=False)
        with self.assertRaises(FileNotFoundError):
            self.compose('x86_64')

    def add_kernel_checksum(self, arch, checksum=None):
        name = subject.archive_name("vmlinux", self.plan["baseline"]["units"]["vmlinux"]["version"], arch)
        raw = self.files[arch]["vmlinux"]
        if checksum is None:
            checksum = (hashlib.sha256(raw).hexdigest() + "  vmlinux\n").encode()
        record = archive(self.assets / name, {"bin/vmlinux": raw, "bin/vmlinux.sha256": checksum})
        next(item for item in self.plan["baseline"]["assets"] if item["name"] == name).update(record)
        return checksum

    def test_owner_addition_through_release_transport_package_and_ci_prepare(self):
        """Real native helper through production stages under restrictive umask.

        Product archives are the existing EROFS fixtures. Only the unrelated
        wheel download is isolated. The other ELF architecture is a deliberately
        non-executed owner fixture, not a native ARM execution claim.
        """
        import sys
        sys.path.insert(0, str(subject.ROOT / 'release'))
        import helper_inputs, source_inputs
        sys.path.insert(0, str(subject.ROOT / 'test/release'))
        import test_helper_discovery as discovery
        def load(name, relative):
            spec = importlib.util.spec_from_file_location(name, subject.ROOT / relative)
            module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
            return module
        producer = load('production_helper_fixture', 'release/build-e2e-helpers.py')
        prepare = load('production_prepare_fixture', 'ci/integration/prepare-artifacts.py')
        owner = discovery.OwnerDiscovery(); owner.setUp(); self.addCleanup(owner.doCleanups)
        roots, git = owner.roots, discovery.git
        selected = {unit: (unit + '-' if unit in ('runtime', 'vmlinux') else '') + 'v1.2.3'
                    for unit in producer.selection.UNITS}
        cases = {}
        for name, root in roots.items():
            (root / 'go.mod').write_text('module github.com/kuasar-sandbox/' + name + '\ngo 1.22\n')
            (root / 'docs').mkdir(exist_ok=True)
            (root / 'README.md').write_text('Fixture owner guide\n')
            (root / 'README_zh.md').write_text('Fixture owner guide\n')
            (root / 'release/guide-inputs.txt').write_text('README.md\nREADME_zh.md\ndocs/\n')
            (root / 'docs/unit.md').write_text('Fixture guide\n')
            suite = root / ('test/e2e/platform' if name == 'platform' else 'test/e2e')
            (suite / 'cases').mkdir(parents=True); (suite / 'lib').mkdir()
            case = 'basic.' + name + '.sh'; cases[name] = [case]
            text = 'exit 0\n'
            if name == 'connector':
                text = 'set -euo pipefail\n"$COMPONENT_PROBE_BIN"\n"$E2E_HELPERS_DIR/component-probe"\n'
                decl = json.loads((root / discovery.c.DECLARATION).read_text())
                decl['helpers'][0].update(env='COMPONENT_PROBE_BIN', cases=[case])
                (root / discovery.c.DECLARATION).write_text(json.dumps(decl))
                # Native cc output is never chmod-normalized by this fixture.
                # The second architecture tests archive validation only.
                with (root / 'release/build-helpers.sh').open('a') as stream:
                    stream.write('python3 -B - "$1" "$2/component-probe" <<\'PYARCH\'\n'
                        'import pathlib,platform,struct,sys\n'
                        'if sys.argv[1] != platform.machine():\n'
                        ' p=pathlib.Path(sys.argv[2]);b=bytearray(p.read_bytes());struct.pack_into("<H",b,18,{"x86_64":62,"aarch64":183}[sys.argv[1]]);p.write_bytes(b)\nPYARCH\n')
            (suite / 'cases' / case).write_text(text)
            (suite / 'lib/common.sh').write_text('true\n')
        platform_root = roots['platform']
        sys.path.insert(0, str(subject.ROOT / "test/e2e"))
        import package_inputs
        for name in package_inputs.PLATFORM_RUNTIME:
            target = platform_root / name; target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(subject.ROOT / name, target)
            # Model a clean Git checkout's tracked mode, not the editor's
            # group-writable worktree mode. Built helper modes stay untouched.
            mode = subprocess.check_output(['git', '-C', str(subject.ROOT), 'ls-files', '-s', '--', name], text=True).split()[0]
            target.chmod(int(mode, 8) & 0o777)
        (platform_root / 'docs/kuasar-sandbox.md').write_text('Fixture platform guide\n')
        (platform_root / 'docs/kuasar-sandbox_zh.md').write_text('Fixture platform guide\n')
        (roots['guest-runtime'] / 'docs/vmlinux.md').write_text('Independent kernel guide\n')
        (platform_root / 'releases').mkdir()
        manifest = 'version: release-v1.2.3\ndelivery: workbench-v1\ncomponents:\n' + ''.join(
            f'  {unit}: {tag}\n' for unit, tag in selected.items())
        (platform_root / 'releases/release.yaml').write_text(manifest)
        (platform_root / 'releases/daily-preview.yaml').write_text(manifest + 'preview_version: preview.20260101\n')
        for name, root in roots.items():
            git(root, 'add', '.'); git(root, 'commit', '-qm', 'Complete selected owner fixture')
            if name != 'platform': git(root, 'tag', selected['runtime' if name == 'guest-runtime' else name])
        git(roots['guest-runtime'], 'tag', selected['vmlinux'])
        sources = owner.root / 'sources'
        shutil.copytree(roots['guest-runtime'], sources / 'kernel-unit/guest-runtime')
        arch = os.uname().machine
        old_umask = os.umask(0o077)
        self.addCleanup(os.umask, old_umask)
        def wheels(_demo, target, output): output.mkdir(parents=True)
        with patch.object(producer.build_demo_wheels, 'build', side_effect=wheels):
            producer.build(sources, selected, owner.root / 'produced/e2e-helpers',
                           owner.root / 'produced/e2e-wheels', platform_root)
        produced = owner.root / 'produced/e2e-helpers'
        self.assertFalse((produced / 'contract.json').exists())
        source_records = producer.tag_sources.inspect_sources(sources, selected, owner_layout=True)
        identities = {owner: source_records[unit] for owner, unit in producer.tag_sources.OWNER_UNITS.items()}
        identities['platform'] = source_inputs.inspect_platform(platform_root, git(platform_root, 'rev-parse', 'HEAD'))
        contract = producer.helper_inputs.discover(roots, identities)
        original = json.loads((produced / arch / 'helpers.json').read_text())['helpers']['component-probe']
        self.assertEqual(original['mode'], 0o700)
        self.assertEqual(original['owner'], 'connector')
        self.assertEqual(contract['owners']['connector']['source']['tag'], selected['connector'])
        # Actual workflow transport and collect operations, with preserved modes.
        collected = owner.root / 'collected'; collected.mkdir()
        for target in subject.ARCHES:
            archive_path = owner.root / (target + '.tar')
            subprocess.run(['tar', '-cf', str(archive_path), '-C', str(owner.root / 'produced'),
                            'e2e-helpers/' + target, 'e2e-wheels/' + target], check=True)
            extracted = owner.root / ('transport-' + target)
            transport.extract(archive_path, extracted)
            incoming = extracted / 'e2e-helpers'
            shutil.move(incoming / target, collected / target)
        units = owner.root / 'units'; units.mkdir()
        for unit in selected:
            source = producer.tag_sources.source_path(sources, unit, owner_layout=True)
            shutil.copytree(source, units / unit)
        output = owner.root / 'packaged'
        subprocess.run(['bash', str(subject.ROOT / 'release/package-platform.sh'), 'package',
                        'release-v1.2.3', str(units), str(output)], check=True,
                       env={**os.environ, 'PLATFORM_SOURCE_ROOT': str(platform_root),
                            'E2E_HELPER_ROOT': str(collected), 'E2E_WHEEL_ROOT': '', 'PYTHONDONTWRITEBYTECODE':'1'})
        archive_path = output / 'assets/platform-release-v1.2.3.tar.gz'
        raw = owner.root / 'downloaded'; raw.mkdir()
        subprocess.run(['tar', '--no-same-owner', '--no-same-permissions', '-xzf', str(archive_path), '-C', str(raw)], check=True)
        for unit, record in self.plan['baseline']['units'].items():
            product_archive = self.assets / subject.archive_name(unit, record['version'], arch)
            subprocess.run(['tar', '--no-same-owner', '--no-same-permissions', '-xzf', str(product_archive), '-C', str(raw)], check=True)
        result = owner.prepare(raw, case=cases['connector'][0])
        self.assertEqual(result.returncode, 0, result.stderr)
        def execute(work):
            result = subprocess.run([sys.executable, '-B', str(work / 'test/e2e/e2e'), 'run',
                '--workdir', str(work), '--include', cases['connector'][0]], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        execute(owner.root / 'prepared')
        shutil.copy2(archive_path, self.assets / archive_path.name)
        plan = self.plan
        plan.update(schema=3, mode='exact-assets', owners=['platform'], case_files=cases, test_overlays=[], product_sources={},
                    helper_contract=contract, test_revisions=subject.release_test_revisions(
                        {o: row['source']['sha'] for o,row in contract['owners'].items() if o != 'platform'},
                        contract['owners']['platform']['source']['sha']),
                    run_inputs={o: row['source'] for o,row in contract['owners'].items()})
        plan['baseline']['sha'] = contract['owners']['platform']['source']['sha']
        records = producer.tag_sources.inspect_sources(units, selected)
        plan['source_records'] = records
        plan['platform_source'] = contract['owners']['platform']['source']
        plan['baseline']['units'] = {unit: dict(repository=row['repository'], version=row['tag'], sha=row['sha'])
                                     for unit, row in records.items()}
        source_inputs.verify_package(archive_path, roots, cases, records)
        plan['baseline']['assets'] = [row for row in plan['baseline']['assets'] if row['name'] != archive_path.name]
        plan['baseline']['assets'].append(dict(name=archive_path.name,size=archive_path.stat().st_size,digest='sha256:'+subject.digest(archive_path)))
        for target in subject.ARCHES:
            plan['lanes'][target] = dict(products=[], performance=[], selection=subject.suite_selection(['platform'], target, cases))
        delta = owner.root / 'delta'; delta.mkdir()
        (delta / 'outputs.json').write_bytes(subject.canonical(dict(plan_id=subject.check_plan(plan), arch=arch,
            products={}, embedded={}, tests={}, helpers={}, test_revisions=plan['test_revisions'], build_context={},
            helper_contract_sha256=subject.identity(contract))))
        workspace = owner.root / 'ci-prepared'
        observed = prepare.prepare(plan, arch, self.assets, delta, workspace, offline=True)
        self.assertEqual(observed['helper_contract'], subject.helper_contract_module().runtime(contract))
        self.assertEqual(observed['helpers']['component-probe'], original)
        self.assertEqual(subject.digest(workspace / 'fixtures/bin/component-probe'), original['sha256'])
        execute(workspace)

    def test_kernel_checksum_is_preserved_and_included_in_provenance(self):
        for arch in subject.ARCHES:
            expected = self.add_kernel_checksum(arch)
            provenance = self.compose(arch)
            workspace = self.root / "workspaces" / arch
            checksum = workspace / "bin/vmlinux.sha256"
            self.assertEqual(checksum.read_bytes(), expected)
            self.assertEqual(provenance["files"]["bin/vmlinux.sha256"], subject.digest(checksum))
            self.assertNotIn("vmlinux.sha256", provenance["products"])
            subject.verify_workspace(workspace, self.plan, arch)
            checksum.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "changed after composition"):
                subject.verify_workspace(workspace, self.plan, arch)

    def test_kernel_delta_refreshes_existing_checksum_after_identity_validation(self):
        self.plan["product_sources"]["vmlinux"] = {"guest-runtime": "e" * 40}
        for lane in self.plan["lanes"].values():
            lane["products"] = ["manifest-ctl", "vmlinux"]
        for arch in subject.ARCHES:
            old = self.add_kernel_checksum(arch)
            delta = self.delta(arch)
            changed = kernel(arch) + b"candidate kernel body"
            (delta / "bin/vmlinux").write_bytes(changed)
            self.metadata["products"]["vmlinux"]["sha256"] = hashlib.sha256(changed).hexdigest()
            (delta / "outputs.json").write_text(json.dumps(self.metadata))
            provenance = self.compose(arch, delta)
            workspace = self.root / "workspaces" / arch
            actual = (workspace / "bin/vmlinux.sha256").read_bytes()
            self.assertNotEqual(actual, old)
            self.assertEqual(actual, (hashlib.sha256(changed).hexdigest() + "  vmlinux\n").encode())
            self.assertEqual(set(provenance["products"]["vmlinux"]), {"sha256"})
            subject.verify_workspace(workspace, self.plan, arch)

    def test_invalid_baseline_checksum_is_not_hidden_by_kernel_delta(self):
        self.plan["product_sources"]["vmlinux"] = {"guest-runtime": "e" * 40}
        self.plan["lanes"]["x86_64"]["products"] = ["manifest-ctl", "vmlinux"]
        self.add_kernel_checksum("x86_64", b"0" * 64 + b"  vmlinux\n")
        with self.assertRaisesRegex(ValueError, "baseline kernel checksum differs"):
            self.compose()

    def preparation(self, *, mutate=False):
        spec = importlib.util.spec_from_file_location('ci_prepare', Path(__file__).with_name('prepare-artifacts.py'))
        prepare = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(prepare)
        select_plan(self.plan, ['connector'])
        delta = self.delta()
        workspace = self.root / 'prepared/x86_64'
        original_run = subprocess.run
        def invoke(command, **kwargs):
            result = original_run(command, **kwargs)
            if mutate and 'prepare' in command and any(str(arg).endswith('/test/e2e/e2e') for arg in command):
                product = workspace / 'bin/manifest-ctl'
                product.write_bytes(b'changed during preparation')
                provenance = json.loads((workspace / 'provenance.json').read_text())
                provenance['files']['bin/manifest-ctl'] = subject.digest(product)
                (workspace / 'provenance.json').write_text(json.dumps(provenance))
            return result
        with patch.object(prepare.subprocess, 'run', side_effect=invoke):
            return prepare.prepare(self.plan, 'x86_64', self.assets, delta, workspace)

    def test_ci_preparation_calls_the_packaged_public_entry(self):
        prepared = self.preparation()
        self.assertEqual(prepared['prepared_cases'], ['network.tap.sh'])
        self.assertEqual(prepared['preparation_environment'], {'kind': 'native-host'})
        self.assertIn('ARCH', prepared['files'])
        self.assertEqual(prepared['files']['test/e2e/cases/network.tap.sh'],
                         hashlib.sha256(b'#!/bin/sh\nexit 0\n').hexdigest())
        self.assertFalse(list((self.root / 'prepared').glob('compose-*')))

    def test_public_preparation_cannot_reseal_changed_products(self):
        with self.assertRaisesRegex(ValueError, 'public preparation modified composed'):
            self.preparation(mutate=True)

    def test_two_isolated_architectures_retain_baseline_bytes_and_replace_complete_owner(self):
        for arch in subject.ARCHES:
            provenance = self.compose(arch)
            workspace = self.root / "workspaces" / arch
            self.assertEqual(provenance["products"]["store-ctl"]["sha256"],
                             hashlib.sha256(self.files[arch]["store-ctl"]).hexdigest())
            self.assertEqual(set(provenance["products"]["manifest-ctl"]), {"sha256"})
            self.assertFalse((workspace / "test/e2e/lib/accelerator/removed-helper.py").exists())
            self.assertTrue((workspace / "test/e2e/lib/accelerator/new-helper.py").exists())
            subject.verify_workspace(workspace, self.plan, arch)
        self.assertNotEqual(subject.digest(self.root / "workspaces/x86_64/bin/manifest-ctl"),
                            subject.digest(self.root / "workspaces/aarch64/bin/manifest-ctl"))

    def test_test_only_pin_changes_keep_every_product_byte_and_reject_mismatches(self):
        self.plan["product_sources"] = {}
        for lane in self.plan["lanes"].values():
            lane["products"] = []
        self.plan["test_revisions"]["accelerator"]["sha"] = "f" * 40
        for arch in subject.ARCHES:
            delta = self.delta(arch)
            wrong = copy.deepcopy(self.metadata)
            wrong["test_revisions"]["accelerator"]["sha"] = "c" * 40
            (delta / "outputs.json").write_text(json.dumps(wrong))
            with self.assertRaisesRegex(ValueError, "build test pins"):
                self.compose(arch, delta)
            (delta / "outputs.json").write_text(json.dumps(self.metadata))
            provenance = self.compose(arch, delta)
            for name, product in provenance["products"].items():
                self.assertEqual(set(product), {"sha256"})
                self.assertEqual(product["sha256"], hashlib.sha256(self.files[arch][name]).hexdigest())
            workspace = self.root / "workspaces" / arch
            self.assertEqual((workspace / "test/e2e/lib/accelerator/new-helper.py").read_text(), "new helper")
            self.assertFalse({'baseline', 'framework_sha', 'test_revisions', 'build_context'} & set(provenance))
            broken = json.loads((workspace / 'provenance.json').read_text())
            broken['plan_id'] = '0' * 64
            (workspace / 'provenance.json').write_text(json.dumps(broken))
            with self.assertRaisesRegex(ValueError, 'wrong plan/architecture'):
                subject.verify_workspace(workspace, self.plan, arch)
        for wrong in ({}, {**test_revisions(), "orchestrator": {"repository": "other/repo", "sha": "c" * 40, "role": "release"}}):
            with self.assertRaisesRegex(ValueError, "test pin"):
                subject.validate_test_revisions(wrong)

    def test_release_and_later_baseline_bind_tag_sources_and_original_plan(self):
        from test_fixtures import tag_source_plan
        spec = importlib.util.spec_from_file_location("resolver", Path(__file__).with_name("resolve-artifacts.py"))
        resolver = importlib.util.module_from_spec(spec); spec.loader.exec_module(resolver)
        binding_spec = importlib.util.spec_from_file_location("binding", Path(__file__).resolve().parents[2] / "release/bind-validation.py")
        binding = importlib.util.module_from_spec(binding_spec); binding_spec.loader.exec_module(binding)
        version, sha = self.plan['baseline']['version'], self.plan['baseline']['sha']
        units = self.plan['baseline']['units']
        records = tag_source_plan(self.plan)
        manifest = 'delivery: workbench-v1\nversion: ' + version + '\ncomponents:\n' + ''.join(
            f"  {unit}: {row['version']}\n" for unit, row in units.items())
        platform = self.root / 'platform-input'; (platform / 'releases').mkdir(parents=True)
        (platform / 'releases/release.yaml').write_text(manifest)
        (self.root / 'selection.tsv').write_text(''.join(f"{unit}\t{units[unit]['version']}\n" for unit in subject.UNITS))
        (self.root / 'source-records.json').write_text(json.dumps(records))
        receipts = self.workbench_stage()
        fixed = (platform, {unit: row['version'] for unit, row in units.items()}, records,
                 self.plan['platform_source'], WORKBENCH_CASES)
        def historical_inputs(stage, version, sha, output):
            for owner, names in WORKBENCH_CASES.items():
                root = platform / 'test/e2e/platform' if owner == 'platform' else output / 'sources' / resolver.source_inputs.tag_sources.OWNER_UNITS[owner] / 'test/e2e'
                (root / 'cases').mkdir(parents=True, exist_ok=True)
                for name in names:
                    (root / 'cases' / name).write_text('#!/bin/bash\nexit 0\n')
            return fixed
        with patch.object(resolver.source_inputs, 'staged_inputs', side_effect=historical_inputs), patch.object(resolver, 'public'), \
             patch('helper_inputs.discover', return_value=self.plan['helper_contract']), \
             patch.object(resolver.release, 'tag_sha', side_effect=lambda repo, tag: sha if repo == resolver.PLATFORM else 'c' * 40), \
             patch.dict(os.environ, {'RELEASE_VERSION': version, 'PLATFORM_SOURCE_SHA': sha}):
            plan = resolver.exact_assets_plan('a' * 40, self.root)
            self.assertEqual(plan['case_files'], WORKBENCH_CASES)
            self.assertEqual(plan['test_overlays'], [])
            self.assertEqual(plan['product_sources'], {})
            self.assertIn('sandbox.lifecycle.sh', plan['lanes']['x86_64']['selection']['cases'])
            self.assertEqual(plan['test_revisions']['orchestrator']['sha'], 'c' * 40)
            self.assertEqual(plan['source_records'], records)
            with patch.object(resolver.release, 'tag_sha', return_value='e' * 40), self.assertRaisesRegex(ValueError, 'tag moved'):
                resolver.exact_assets_plan('a' * 40, self.root)
            results = {arch: architecture_result(plan, arch) for arch in subject.ARCHES}
            wrong = copy.deepcopy(results); wrong['aarch64']['test_revisions']['orchestrator']['sha'] = 'f' * 40
            with self.assertRaisesRegex(ValueError, 'result test pins'):
                subject.collect_results(plan, wrong)
            notes = self.root / 'release-notes.md'; notes.write_text('Exact stage\n')
            binding.bind(self.root, plan, subject.collect_results(plan, results), workbench_results(plan, receipts))
            state = {'tag_name': version, 'target_commitish': 'main', 'draft': False, 'prerelease': False,
                     'id': 1, 'body': notes.read_text(),
                     'assets': [dict(row, id=i, state='uploaded') for i, row in enumerate(plan['baseline']['assets'], 1)]}
            with patch.object(resolver.release, 'api_optional', return_value=state), \
                 patch.object(resolver.release, 'aggregate_runs', side_effect=AssertionError('no history')), \
                 patch.object(resolver, 'source_text', return_value=manifest) as retrieve:
                baseline = resolver.aggregate(version)
                self.assertEqual(baseline['units'], plan['baseline']['units'])
                self.assertNotIn('validation_plan', baseline)
                self.assertNotIn('test_revisions', baseline)
                retrieve.assert_called_with(resolver.PLATFORM, version, 'releases/release.yaml')
                state['body'] = 'Human notes only'
                self.assertEqual(resolver.aggregate(version), baseline)

    def test_baseline_and_candidate_tampering_fail(self):
        delta = self.delta()
        candidate = (delta / "bin/manifest-ctl").read_bytes()
        with (delta / "bin/manifest-ctl").open("ab") as file:
            file.write(b"tamper")
        with self.assertRaisesRegex(ValueError, "candidate digest"):
            self.compose(delta=delta)
        (delta / "bin/manifest-ctl").write_bytes(candidate)
        asset = self.assets / self.plan["baseline"]["assets"][0]["name"]
        with asset.open("ab") as file:
            file.write(b"tamper")
        with self.assertRaisesRegex(ValueError, "baseline asset digest"):
            self.compose(delta=delta)

    def test_unplanned_product_and_wrong_architecture_fail(self):
        delta = self.delta()
        (delta / "bin/connector-ctl").write_bytes(elf("x86_64", "unowned"))
        with self.assertRaisesRegex(ValueError, "undeclared candidate"):
            self.compose(delta=delta)
        (delta / "bin/connector-ctl").unlink()
        path = delta / "bin/manifest-ctl"
        path.write_bytes(elf("aarch64", "wrong target"))
        self.metadata["products"]["manifest-ctl"]["sha256"] = subject.digest(path)
        (delta / "outputs.json").write_text(json.dumps(self.metadata))
        with self.assertRaisesRegex(ValueError, "wrong ELF architecture"):
            self.compose(delta=delta)

    def test_candidate_init_must_reach_embedded_runtime(self):
        self.plan["lanes"]["x86_64"]["products"] = ["sandbox-init"]
        self.plan["product_sources"]["sandbox-init"] = {"guest-runtime": "f" * 40}
        with self.assertRaisesRegex(ValueError, "embedded init differs"):
            self.compose()

    def test_usage_probe_is_a_required_target_helper(self):
        select_plan(self.plan, ["sandboxer"])
        delta = self.delta()
        with self.assertRaisesRegex(ValueError, "helper receipt differs from trusted inventory"):
            self.compose(delta=delta)
        helpers = subject.planned_helpers(self.plan["lanes"]["x86_64"]["selection"])
        self.assertEqual(helpers["usage-probe"], "sandboxer")
        (delta / "helpers").mkdir()
        self.metadata["helpers"] = {}
        for name, owner in helpers.items():
            path = delta / "helpers" / name
            path.write_bytes(elf("x86_64", name))
            path.chmod(0o755)
            self.metadata["helpers"][name] = dict(subject.helper_contract_module().runtime(self.plan['helper_contract'])['helpers'][name],
                size=path.stat().st_size, mode=0o755, sha256=subject.digest(path))
        (delta / "outputs.json").write_text(json.dumps(self.metadata))
        provenance = self.compose(delta=delta)
        probe = self.root / "workspaces/x86_64/fixtures/bin/usage-probe"
        self.assertEqual(subject.digest(probe), provenance["helpers"]["usage-probe"]["sha256"])
        probe.unlink()
        with self.assertRaisesRegex(ValueError, "prepared workspace changed"):
            subject.verify_workspace(self.root / "workspaces/x86_64", self.plan, "x86_64")

    def test_proxy_helper_runtime_metadata_and_bytes_survive_preparation(self):
        select_plan(self.plan, ["orchestrator"])
        self.plan["test_revisions"]["orchestrator"]["sha"] = "f" * 40
        delta = self.delta()
        helpers = subject.planned_helpers(self.plan["lanes"]["x86_64"]["selection"])
        self.assertEqual(helpers["custom-proxy"], "orchestrator")
        self.assertNotIn("custom-proxy", subject.planned_helpers(self.plan["lanes"]["aarch64"]["selection"]))
        with self.assertRaisesRegex(ValueError, "helper receipt differs from trusted inventory"):
            self.compose(delta=delta)
        (delta / "helpers").mkdir()
        self.metadata["helpers"] = {}
        for name, owner in helpers.items():
            path = delta / "helpers" / name
            path.write_bytes(elf("x86_64", name))
            path.chmod(0o755)
            self.metadata["helpers"][name] = dict(subject.helper_contract_module().runtime(self.plan['helper_contract'])['helpers'][name],
                size=path.stat().st_size, mode=0o755, sha256=subject.digest(path))
        self.assertEqual(helpers['node-ctl-runner-test'], 'orchestrator')
        runner_helper = self.metadata['helpers']['node-ctl-runner-test']
        runner_helper['sha256'] = 'c' * 64
        (delta / 'outputs.json').write_text(json.dumps(self.metadata))
        with self.assertRaisesRegex(ValueError, 'helper runtime fields or bytes differ: node-ctl-runner-test'):
            self.compose(delta=delta)
        runner_helper['sha256'] = subject.digest(delta / 'helpers/node-ctl-runner-test')
        helper = self.metadata["helpers"]["custom-proxy"]
        helper["sha256"] = "c" * 64
        (delta / "outputs.json").write_text(json.dumps(self.metadata))
        with self.assertRaisesRegex(ValueError, "helper runtime fields or bytes differ: custom-proxy"):
            self.compose(delta=delta)
        helper['sha256'] = subject.digest(delta / 'helpers/custom-proxy')
        (delta / "outputs.json").write_text(json.dumps(self.metadata))
        provenance = self.compose(delta=delta)
        prepared = self.root / "workspaces/x86_64/fixtures/bin/custom-proxy"
        self.assertEqual(subject.digest(prepared), provenance["helpers"]["custom-proxy"]["sha256"])
        runner_prepared = self.root / 'workspaces/x86_64/fixtures/bin/node-ctl-runner-test'
        self.assertEqual(subject.digest(runner_prepared), provenance['helpers']['node-ctl-runner-test']['sha256'])
        prepared.unlink()
        with self.assertRaisesRegex(ValueError, "prepared workspace changed"):
            subject.verify_workspace(self.root / "workspaces/x86_64", self.plan, "x86_64")

    def test_guest_execution_binds_init_to_the_validated_runtime_bytes(self):
        # A legal unchanged runtime may embed a different init revision than the
        # separately published sandboxer unit. Candidate-init equality is checked
        # separately; execution must retain this baseline's embedded identity.
        files = dict(self.files["x86_64"])
        files["sandbox-init"] = elf("x86_64", "separately published init")
        for unit in ("sandboxer", "runtime"):
            version = self.plan['baseline']['units'][unit]['version']
            name = subject.archive_name(unit, version, "x86_64")
            record = archive(self.assets / name, {"bin/" + key: data for key, data in files.items()
                             if ("sandboxer" if key == "sandbox-init" else subject.PRODUCTS[key]) == unit})
            self.plan["baseline"]["assets"] = [record if entry["name"] == name else entry
                                               for entry in self.plan["baseline"]["assets"]]
        provenance = self.compose()
        self.assertNotEqual(provenance["embedded"]["init"], provenance["products"]["sandbox-init"]["sha256"])
        spec = importlib.util.spec_from_file_location("prepared_inputs", Path(__file__).resolve().parents[2] / "test/e2e/lib/workspace.py")
        inputs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inputs)
        environment = inputs.case_environment(self.root / "workspaces/x86_64", provenance, "sandbox.lifecycle.sh")
        self.assertEqual(environment["KUASAR_EXPECTED_RUNTIME_INIT_SHA256"], provenance["embedded"]["init"])

    def test_missing_selected_inputs_cannot_fall_back_to_source(self):
        self.plan["baseline"]["assets"] = [record for record in self.plan["baseline"]["assets"]
                                                  if "aarch64" not in record["name"]]
        with self.assertRaisesRegex(ValueError, "explicit ARM initialization"):
            self.compose("aarch64")
        delta = self.delta()
        (delta / "test/e2e/accelerator/cases/storage.cache.sh").unlink()
        self.metadata["tests"]["accelerator"].pop("cases/storage.cache.sh")
        (delta / "outputs.json").write_text(json.dumps(self.metadata))
        with self.assertRaisesRegex(ValueError, "missing pinned case"):
            self.compose(delta=delta)

    def test_orchestrator_config_and_app_are_product_inputs(self):
        expected = sorted(name for name, unit in subject.PRODUCTS.items() if unit == "orchestrator")
        for path in ("config/config.go", "app/proxy/proxy.go"):
            self.assertEqual(subject.changed_products({"orchestrator": [path]}), expected)
        for path in ("docs/orchestrator.md", "test/e2e/run_all.sh", "app/proxy/proxy_test.go"):
            self.assertEqual(subject.changed_products({"orchestrator": [path]}), [])

    def test_current_guest_changes_do_not_rebuild_retired_mkfs(self):
        products = subject.changed_products({"guest-runtime": [
            "Makefile", "native-deps/Makefile", "native-deps/deps/common.sh",
            "native-deps/deps/build-erofs.sh", "native-deps/deps/erofs-patches/series"]})
        self.assertEqual(set(products), {"sandbox-init", "flatten-ctl", "sandbox-runtime.bundle", "vmlinux"})
        self.assertEqual(subject.changed_products({"guest-runtime": [
            "native-deps/deps/erofs-patches/series"]}), [])

    def test_linked_product_closure_and_platform_test_only_change(self):
        self.assertEqual(subject.changed_products({"platform": ["test/e2e/run_all.sh"]}), [])
        self.assertEqual(subject.changed_products({"accelerator": ["docs/accelerator.md"]}), [])
        products = subject.changed_products({"guest-runtime": ["cmd/sandbox-init/main.go"]})
        self.assertIn("sandbox-runtime.bundle", products)
        self.assertNotIn("node-ctl", products)
        products = subject.changed_products({"accelerator": ["pkg/flatten/flatten.go"]})
        self.assertIn("flatten-ctl", products)
        self.assertIn("sandbox-runtime.bundle", products)
        self.assertNotIn("sandbox-ctl", products)

    def test_carrier_changes_rebuild_readers_without_changing_storage_sources(self):
        products = subject.changed_products({"accelerator": ["pkg/tarstream/write.go"]})
        for product in ("flatten-ctl", "sandbox-runtime.bundle", "sandbox-ctl", "node-ctl"):
            self.assertIn(product, products)
        for product in ("sandbox-init", "cloud-hypervisor", "vmlinux"):
            self.assertNotIn(product, products)
        self.assertEqual(subject.changed_products({"accelerator": ["pkg/tarstream/write_test.go"]}), [])

    def test_storage_library_rebuilds_node_checkpoint_reader(self):
        products = subject.changed_products({"sandboxer": ["pkg/diffstore/checkpoint.go"]})
        self.assertIn("sandbox-ctl", products)
        self.assertIn("node-ctl", products)
        self.assertNotIn("cluster-ctl", products)
        self.assertNotIn("node-ctl", subject.changed_products({"sandboxer": ["cmd/sandbox-ctl/run.go"]}))
        self.assertEqual(subject.changed_products({"sandboxer": ["pkg/diffstore/checkpoint_test.go"]}), [])

    def test_results_require_both_exact_architectures_and_predeclared_suites(self):
        results = {arch: architecture_result(self.plan, arch) for arch in subject.ARCHES}
        subject.collect_results(self.plan, results)
        with self.assertRaisesRegex(ValueError, "both architecture"):
            subject.collect_results(self.plan, {"x86_64": results["x86_64"]})
        results["aarch64"] = copy.deepcopy(results["aarch64"])
        results["aarch64"]["selection"]["cases"] = []
        with self.assertRaisesRegex(ValueError, "did not pass"):
            subject.collect_results(self.plan, results)

    def test_shards_require_all_selected_cases_and_one_prepared_identity(self):
        select_plan(self.plan, ["platform"])
        arch = "x86_64"
        results = {shard: {"arch": arch, "shard": shard, "plan_id": subject.identity(self.plan),
                          "test_revisions": self.plan["test_revisions"],
                          "cases": cases, "conclusion": "success", "provenance_sha256": "a" * 64,
                          "timings": [{"case": case, "exit_code": 0, "wall_seconds": 0.1} for case in cases]}
                   for shard, cases in subject.shards(self.plan["lanes"][arch]["selection"]).items()}
        for shard, record in results.items():
            if record['cases']:
                record['preparation_environment'] = {'kind': 'clean-container', 'verified': True,
                                                    'compilers': [], 'component_source_trees': [], 'image_id': 'sha256:' + 'd' * 64}
            if subject.requires_clean_runtime(arch, shard):
                record['environment'] = {'kind': 'clean-container', 'verified': True,
                                         'compilers': [], 'component_source_trees': [], 'image_id': 'sha256:' + 'e' * 64}
        results['performance'] = {'arch': arch, 'plan_id': subject.identity(self.plan),
                                  'test_revisions': self.plan['test_revisions'], 'conclusion': 'success',
                                  'provenance_sha256': 'a' * 64, 'checks': ['working-set-smoke'],
                                  'timings': [{'case': 'working-set-smoke', 'exit_code': 0, 'wall_seconds': 0.1}]}
        subject.collect_shard_results(self.plan, arch, results)
        missing_prepare = copy.deepcopy(results)
        missing_prepare['storage']['preparation_environment']['verified'] = False
        with self.assertRaisesRegex(ValueError, 'source/compiler-free'):
            subject.collect_shard_results(self.plan, arch, missing_prepare)
        missing_clean = copy.deepcopy(results)
        missing_clean['storage']['environment']['verified'] = False
        with self.assertRaisesRegex(ValueError, 'source/compiler-free'):
            subject.collect_shard_results(self.plan, arch, missing_clean)
        incomplete = dict(results)
        del incomplete["sandbox"]
        with self.assertRaisesRegex(ValueError, "validation results"):
            subject.collect_shard_results(self.plan, arch, incomplete)
        results["orchestrator"]["provenance_sha256"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "different prepared"):
            subject.collect_shard_results(self.plan, arch, results)

    def test_transport_rejects_unsafe_inputs_and_preserves_executable_mode(self):
        path = self.root / "transport.tar.gz"
        with tarfile.open(path, "w:gz") as output:
            entry = tarfile.TarInfo("bin/tool")
            entry.size, entry.mode = len(b"executable"), 0o755
            output.addfile(entry, io.BytesIO(b"executable"))
        destination = self.root / "transport"
        transport.extract(path, destination)
        self.assertEqual((destination / "bin/tool").read_bytes(), b"executable")
        self.assertEqual((destination / "bin/tool").stat().st_mode & 0o777, 0o755)
        for name, kind, mode in (("../escape", tarfile.REGTYPE, 0o644),
                                 ("link", tarfile.SYMTYPE, 0o644),
                                 ("writable", tarfile.REGTYPE, 0o777)):
            with self.subTest(name=name), tarfile.open(path, "w:gz") as output:
                entry = tarfile.TarInfo(name)
                entry.type, entry.mode, entry.linkname = kind, mode, "/outside"
                output.addfile(entry)
            with self.assertRaises(ValueError):
                transport.extract(path, self.root / "rejected")
            self.assertFalse((self.root / "rejected").exists())

    def test_publication_binds_both_results_to_unchanged_stage_bytes(self):
        spec = importlib.util.spec_from_file_location("binding", Path(__file__).resolve().parents[2] / "release/bind-validation.py")
        binding = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(binding)
        receipts = self.workbench_stage()
        from test_fixtures import tag_source_plan
        (self.root / "source-records.json").write_text(json.dumps(tag_source_plan(self.plan)))
        workbench = workbench_results(self.plan, receipts)
        results = {arch: architecture_result(self.plan, arch) for arch in subject.ARCHES}
        validation = subject.collect_results(self.plan, results)
        notes = self.root / "release-notes.md"
        (self.root / "test-revisions.json").write_text(json.dumps(
            {owner: record["sha"] for owner, record in self.plan["test_revisions"].items() if owner != "platform"}))
        notes.write_text("Original release notes\n")
        hashes = subject.tree_files(self.assets)
        binding.bind(self.root, self.plan, validation, workbench)
        self.assertEqual(subject.tree_files(self.assets), hashes)
        self.assertTrue(notes.read_text().startswith("Original release notes\n"))
        notes.write_text("Original release notes\n")
        asset = self.assets / next(iter(hashes))
        with asset.open("ab") as output:
            output.write(b"changed after validation")
        with self.assertRaisesRegex(ValueError, "publisher bytes differ"):
            binding.bind(self.root, self.plan, validation, workbench)
        self.assertEqual(notes.read_text(), "Original release notes\n")

    def test_connector_source_failures_block_connector_and_platform(self):
        spec = importlib.util.spec_from_file_location("source_checks", Path(__file__).with_name("run-source-checks.py"))
        source_checks = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(source_checks)
        self.plan["sources"] = {owner: {"repository": "kuasar-sandbox/" + owner, "sha": "c" * 40}
                                for owner in subject.OWNERS}
        def checkout(repository, sha, destination):
            destination.mkdir()
        def execute(command, *, cwd, env):
            code = 33 if cwd.name == "connector" and command == ["bash", "scripts/ci-source-checks.sh"] else 0
            return subprocess.CompletedProcess(command, code)
        for owner in ("connector", "platform"):
            select_plan(self.plan, [owner])
            result = self.root / (owner + "-source-result.json")
            with patch.object(source_checks.source_inputs, "copy_run_inputs", side_effect=restore_using(checkout)), \
                 patch.object(source_checks.subprocess, "run", side_effect=execute), \
                 patch.object(source_checks, "workspace", side_effect=lambda root, owner, env: dict(env, GOWORK="off")):
                with self.assertRaisesRegex(ValueError, "required source check failed: connector-unit-race-vet"):
                    source_checks.execute(self.plan, self.root / (owner + "-sources"), result)
            record = json.loads(result.read_text())
            self.assertEqual(record["conclusion"], "failure")
            self.assertEqual(record["checks"][-1]["name"], "connector-unit-race-vet")
            self.assertEqual(record["checks"][-1]["exit_code"], 33)


class StreamingTransportContracts(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def archive(self, name, rows, mode="w:gz"):
        path = self.root / name
        with tarfile.open(path, mode) as output:
            for name, content, kind, permissions in rows:
                item = tarfile.TarInfo(name)
                item.type, item.mode = kind, permissions
                item.size = len(content) if kind == tarfile.REGTYPE else 0
                item.linkname = "before" if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE) else ""
                output.addfile(item, io.BytesIO(content) if item.isfile() else None)
        return path

    def test_plain_and_compressed_layouts_keep_contents_and_modes(self):
        rows = [("aarch64", b"", tarfile.DIRTYPE, 0o755),
                ("aarch64/bin/tool", b"executable", tarfile.REGTYPE, 0o755),
                ("aarch64/share/data", b"read only", tarfile.REGTYPE, 0o444),
                ("aarch64/empty", b"", tarfile.REGTYPE, 0o644)]
        for suffix, mode in (("tar", "w"), ("gz", "w:gz"), ("bz2", "w:bz2"), ("xz", "w:xz")):
            with self.subTest(compression=suffix):
                path = self.archive("input." + suffix, rows, mode)
                target = self.root / ("out-" + suffix)
                transport.extract(path, target)
                self.assertEqual({str(p.relative_to(target)) for p in target.rglob("*") if p.is_file()},
                                 {row[0] for row in rows if row[2] == tarfile.REGTYPE})
                for name, content, kind, permissions in rows:
                    if kind == tarfile.REGTYPE:
                        self.assertEqual((target / name).read_bytes(), content)
                        self.assertEqual((target / name).stat().st_mode & 0o777, permissions)

    def test_gzip_contents_are_read_without_backward_decompression(self):
        import gzip
        body = bytes(range(256)) * 1024
        path = self.archive("input.gz", [("first", body, tarfile.REGTYPE, 0o644),
                                       ("last", body[::-1], tarfile.REGTYPE, 0o755)])
        original = gzip.GzipFile.seek
        seeks = []

        def forward_only(stream, offset, whence=0):
            position = original(stream, 0, 1)
            destination = offset if whence == 0 else position + offset
            self.assertGreaterEqual(destination, position, "compressed input rewound")
            seeks.append((position, destination))
            return original(stream, offset, whence)

        with patch.object(gzip.GzipFile, "seek", forward_only):
            transport.extract(path, self.root / "out")
        self.assertTrue(seeks)
        self.assertEqual((self.root / "out/first").read_bytes(), body)
        self.assertEqual((self.root / "out/last").read_bytes(), body[::-1])

    def test_late_invalid_members_never_publish_partial_output(self):
        first = ("before", b"copied before a later error", tarfile.REGTYPE, 0o644)
        for name, kind, permissions in (
                ("../escape", tarfile.REGTYPE, 0o644),
                ("/absolute", tarfile.REGTYPE, 0o644),
                ("parent/../escape", tarfile.REGTYPE, 0o644),
                ("before", tarfile.REGTYPE, 0o644),
                ("link", tarfile.SYMTYPE, 0o644),
                ("hardlink", tarfile.LNKTYPE, 0o644),
                ("device", tarfile.CHRTYPE, 0o644),
                ("fifo", tarfile.FIFOTYPE, 0o644),
                ("writable", tarfile.REGTYPE, 0o666),
                ("setuid", tarfile.REGTYPE, 0o4755)):
            with self.subTest(name=name):
                path = self.archive("bad.gz", [first, (name, b"", kind, permissions)])
                before = set(self.root.iterdir())
                with self.assertRaises(ValueError):
                    transport.extract(path, self.root / "rejected")
                self.assertEqual(set(self.root.iterdir()), before)
                self.assertFalse((self.root / "rejected").exists())
                self.assertFalse((self.root / "escape").exists())

    def test_truncated_payload_header_and_gzip_trailer_leave_no_destination(self):
        import gzip
        path = self.archive("full.tar", [("before", b"good", tarfile.REGTYPE, 0o644),
                                        ("large", b"payload" * 2048, tarfile.REGTYPE, 0o644)], "w")
        plain = path.read_bytes()
        compressed = gzip.compress(plain)
        damaged = bytearray(plain); damaged[0] ^= 1  # Invalid first header, as rejected by tarfile.
        variants = {"payload": plain[:1600], "header": bytes(damaged),
                    "gzip-body": compressed[:len(compressed) // 2],
                    "gzip-footer": compressed[:-4],
                    "gzip-crc": compressed[:-8] + bytes([compressed[-8] ^ 1]) + compressed[-7:]}
        for name, content in variants.items():
            with self.subTest(damage=name):
                path = self.root / name; path.write_bytes(content)
                before = set(self.root.iterdir())
                destination = self.root / ("rejected-" + name)
                with self.assertRaises((tarfile.TarError, OSError, EOFError)):
                    transport.extract(path, destination)
                self.assertEqual(set(self.root.iterdir()), before)
                self.assertFalse(destination.exists())

    def test_existing_directory_file_or_dangling_link_is_untouched(self):
        path = self.archive("input.tar", [("input", b"data", tarfile.REGTYPE, 0o644)], "w")
        directory = self.root / "directory"; directory.mkdir()
        (directory / "sentinel").write_bytes(b"keep")
        file = self.root / "file"; file.write_bytes(b"keep")
        link = self.root / "link"; link.symlink_to(self.root / "absent")
        for target in (directory, file, link):
            with self.subTest(target=target.name), self.assertRaises(ValueError):
                transport.extract(path, target)
        self.assertEqual((directory / "sentinel").read_bytes(), b"keep")
        self.assertEqual(file.read_bytes(), b"keep")
        self.assertTrue(link.is_symlink())


class FailureDiagnosticContracts(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('bounded_case_diagnostics', Path(__file__).with_name('run-artifact-tests.py'))
        self.driver = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.driver)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / 'scratch'
        self.case = 'snapshot.fixture.sh'
        self.out = self.state / 'out' / self.case; self.out.mkdir(parents=True)
        self.work = self.state / 'cases' / self.case; self.work.mkdir(parents=True)
        self.public = {'cases': [self.case], 'timings': [
            {'case': self.case, 'exit_code': 23, 'wall_seconds': 0.25}]}

    def capture(self, public=None, destination=None):
        public = self.public if public is None else public
        destination = destination or self.root / 'retained'
        budget = self.driver.diagnostic_budget(destination)
        try:
            self.driver.capture_failed_diagnostics(self.state, public, public['cases'], budget)
        finally:
            if budget['fd'] is not None:
                os.close(budget['fd'])
        return destination

    def test_links_special_files_binary_disks_and_unselected_cases_are_not_retained(self):
        (self.out / 'cache.log').write_text('owned failure\n')
        (self.out / 'phases.jsonl').write_text('{"exit_code":23}\n')
        outside = self.root / 'outside'; outside.write_text('never-copy-private')
        (self.out / 'linked.log').symlink_to(outside)
        os.link(outside, self.out / 'hard-linked.log')
        os.mkfifo(self.out / 'pipe.log')
        stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(stream.close)
        stream.bind(str(self.out / 'socket.log'))
        (self.out / 'directory.log').mkdir()
        (self.out / 'binary.log').write_bytes(b'\0never-copy-private')
        (self.out / 'disk.img').write_bytes(b'never-copy-private')
        (self.work / 'cache.yaml').symlink_to(outside)
        for name in ('snapshot.success.sh', 'snapshot.not-run.sh'):
            directory = self.state / 'out' / name; directory.mkdir()
            (directory / 'cache.log').write_text('never-copy-private')
        self.public['cases'] += ['snapshot.success.sh', 'snapshot.not-run.sh']
        self.public['timings'].append({'case': 'snapshot.success.sh', 'exit_code': 0, 'wall_seconds': 0.1})
        retained = self.capture()
        self.assertEqual({p.name for p in (retained / self.case).iterdir()}, {'cache.log', 'phases.jsonl'})
        self.assertEqual({p.name for p in retained.iterdir()}, {self.case, 'index.json'})
        index = json.loads((retained / 'index.json').read_text())
        self.assertGreaterEqual(index['skipped']['unsafe_or_unreadable_file'], 6)
        self.assertEqual(index['cases'][0]['configs'], {})
        self.assertEqual(outside.read_text(), 'never-copy-private')

    def test_output_and_work_directory_links_cannot_escape_the_owned_state(self):
        for part in ('out', 'cases'):
            directory = self.state / part
            shutil.rmtree(directory)
            outside = self.root / ('outside-' + part)
            (outside / self.case).mkdir(parents=True)
            (outside / self.case / 'cache.log').write_text('outside-secret')
            (outside / self.case / 'cache.yaml').write_text('listen: 127.0.0.1:12345\n')
            directory.symlink_to(outside, target_is_directory=True)
        retained = self.capture()
        index = json.loads((retained / 'index.json').read_text())
        self.assertEqual(index['cases'][0]['logs'], [])
        self.assertEqual(index['cases'][0]['configs'], {})
        self.assertEqual(list((retained / self.case).iterdir()), [])

    def test_utf8_tail_boundaries_preserve_complete_characters_and_empty_logs(self):
        (self.out / 'unicode.log').write_text('界' * 10 + 'END\n')
        (self.out / 'partial.log').write_bytes(b'begin' + '界'.encode()[:2])
        (self.out / 'empty.log').touch()
        with patch.object(self.driver, 'DIAGNOSTIC_FILE_BYTES', 9):
            retained = self.capture()
        self.assertEqual((retained / self.case / 'unicode.log').read_text(), '界END\n')
        self.assertEqual((retained / self.case / 'partial.log').read_text(), 'begin')
        self.assertEqual((retained / self.case / 'empty.log').read_bytes(), b'')
        rows = {row['name']: row for row in json.loads((retained / 'index.json').read_text())['cases'][0]['logs']}
        self.assertTrue(rows['unicode.log']['truncated'])
        self.assertLessEqual(rows['unicode.log']['retained_bytes'], 9)

    def test_file_and_byte_limits_include_the_index_and_replacement_reserve(self):
        for i in range(6):
            (self.out / f'{i}.log').write_bytes(b'x' * 1024)
        with patch.object(self.driver, 'DIAGNOSTIC_FILES', 4):
            retained = self.capture(destination=self.root / 'file-limited')
        self.assertEqual(len(list((retained / self.case).iterdir())), 2)
        self.assertLessEqual(len([p for p in retained.rglob('*') if p.is_file()]), 4)
        total = 2 * self.driver.DIAGNOSTIC_INDEX_BYTES + 257
        with patch.object(self.driver, 'DIAGNOSTIC_BYTES', total):
            retained = self.capture(destination=self.root / 'byte-limited')
        self.assertEqual(sum(p.stat().st_size for p in (retained / self.case).iterdir()), 257)
        self.assertLessEqual(sum(p.stat().st_size for p in retained.rglob('*') if p.is_file()), total)
        self.assertLessEqual((retained / 'index.json').stat().st_size, self.driver.DIAGNOSTIC_INDEX_BYTES)

    def test_directory_enumeration_and_rejection_metadata_are_bounded(self):
        for i in range(80):
            (self.out / (str(i) + 'x' * 180 + '.log')).touch()
        with patch.object(self.driver, 'DIAGNOSTIC_ENTRIES', 7):
            retained = self.capture()
        index = json.loads((retained / 'index.json').read_text())
        self.assertEqual(index['skipped']['entry_limit'], 1)
        self.assertEqual(index['cases'][0]['logs'], [])
        self.assertLess((retained / 'index.json').stat().st_size, 2048)
        self.assertNotIn('x' * 180, (retained / 'index.json').read_text())

    def test_case_limit_and_config_summary_never_export_raw_or_arbitrary_values(self):
        names = [f'snapshot.{i:02d}.' + 'x' * 100 + '.sh' for i in range(12)]
        for name in names:
            (self.state / 'out' / name).mkdir()
            work = self.state / 'cases' / name; work.mkdir()
            (work / 'cache.yaml').write_text('mode: tiered\nlisten: 127.0.0.1:12345\n'
                'health_listen: 127.0.0.1:23456\nendpoint: https://user:private-secret@example.test\n'
                'rocks: {path: /private-secret/path, disk_bytes: 2GiB, mem_ratio: 0.1, direct_reads: false}\n'
                'password: private-secret\napi_key: private-secret\n')
        public = {'cases': names, 'timings': [{'case': name, 'exit_code': 23, 'wall_seconds': 0.1} for name in names]}
        retained = self.capture(public)
        text = (retained / 'index.json').read_text(); index = json.loads(text)
        self.assertEqual(len(index['cases']), self.driver.DIAGNOSTIC_CASES)
        self.assertEqual(index['skipped']['case_limit'], 4)
        self.assertNotIn('private-secret', text)
        self.assertIn('127.0.0.1:23456', text)
        self.assertLessEqual(len(text.encode()), self.driver.DIAGNOSTIC_INDEX_BYTES)

    def test_outer_export_rechecks_links_budgets_and_config_scalar_allowlist(self):
        (self.out / 'cache.log').write_text('owned cache log')
        retained = self.capture()
        index_path = retained / 'index.json'; index = json.loads(index_path.read_text())
        index['cases'][0]['configs']['cache.yaml'] = {'size': 12, 'sha256': 'a' * 64,
            'literal_scalars': [{'key': 'api_key', 'value': 'private-secret'},
                               {'key': 'listen', 'value': '127.0.0.1:12345'}], 'raw': 'private-secret'}
        index_path.write_text(json.dumps(index))
        outside = self.root / 'outside-export'; outside.mkdir()
        (outside / 'cache.log').write_text('private-secret')
        shutil.rmtree(retained / self.case)
        (retained / self.case).symlink_to(outside, target_is_directory=True)
        destination = self.root / 'artifact'
        self.driver.export_failed_diagnostics(retained, destination, self.public)
        exported = (destination / 'index.json').read_text()
        self.assertNotIn('private-secret', exported)
        self.assertEqual(list((destination / self.case).iterdir()), [])
        self.assertIn('127.0.0.1:12345', exported)

    def test_outer_export_preserves_collection_truncation_and_bounded_omission_counts(self):
        original_size = self.driver.DIAGNOSTIC_FILE_BYTES + 123
        (self.out / 'cache.log').write_bytes(b'x' * original_size)
        (self.out / 'unsafe.log').symlink_to(self.root / 'missing-private-target')
        retained = self.capture()
        index_path = retained / 'index.json'; index = json.loads(index_path.read_text())
        index['skipped'].update({'private-secret': 123, 'payload_limit': True, 'case_limit': 10**1000})
        index['limits']['private-secret'] = 'never-export'
        index['cases'][0]['logs'].append({'name': '../private-secret.log', 'observed_size': 12,
            'retained_bytes': 12, 'truncated': False})
        index_path.write_text(json.dumps(index))
        destination = self.root / 'artifact'
        self.driver.export_failed_diagnostics(retained, destination, self.public)
        text = (destination / 'index.json').read_text(); exported = json.loads(text)
        self.assertEqual(exported['stage'], 'export')
        self.assertEqual(exported['collection']['skipped']['unsafe_or_unreadable_file'], 1)
        self.assertNotIn('payload_limit', exported['collection']['skipped'])
        self.assertNotIn('case_limit', exported['collection']['skipped'])
        self.assertNotIn('private-secret', text)
        self.assertNotIn('never-export', text)
        self.assertEqual(exported['cases'][0]['collection_logs'], [{'name': 'cache.log',
            'observed_size': original_size, 'retained_bytes': self.driver.DIAGNOSTIC_FILE_BYTES,
            'truncated': True}])
        self.assertEqual(exported['cases'][0]['logs'][0]['observed_size'], self.driver.DIAGNOSTIC_FILE_BYTES)
        self.assertFalse(exported['cases'][0]['logs'][0]['truncated'])
        self.assertEqual((destination / self.case / 'cache.log').stat().st_size, self.driver.DIAGNOSTIC_FILE_BYTES)

    def test_runtime_logs_and_journals_survive_both_stages_without_recursive_or_linked_export(self):
        runtime = self.out / 'runtime'; runtime.mkdir()
        (runtime / 'low-allocatable-2.journal').write_text('owned CH journal\n')
        (runtime / 'master.log').write_text('owned Master log\n')
        (self.out / 'case.journal').write_text('owned top-level journal\n')
        deeper = runtime / 'nested'; deeper.mkdir()
        (deeper / 'private.log').write_text('never-export-private')
        (runtime / 'manifest.yaml').write_text('secret: never-export-private')
        retained = self.capture()
        destination = self.root / 'artifact'
        self.driver.export_failed_diagnostics(retained, destination, self.public)
        self.assertEqual((destination / self.case / 'runtime/low-allocatable-2.journal').read_text(), 'owned CH journal\n')
        self.assertEqual((destination / self.case / 'runtime/master.log').read_text(), 'owned Master log\n')
        self.assertEqual((destination / self.case / 'case.journal').read_text(), 'owned top-level journal\n')
        self.assertEqual({p.name for p in (destination / self.case / 'runtime').iterdir()},
                         {'low-allocatable-2.journal', 'master.log'})
        index = json.loads((destination / 'index.json').read_text())
        self.assertEqual({row['name'] for row in index['cases'][0]['collection_logs']},
                         {'runtime/low-allocatable-2.journal', 'runtime/master.log', 'case.journal'})
        self.assertEqual({row['name'] for row in index['cases'][0]['logs']},
                         {'runtime/low-allocatable-2.journal', 'runtime/master.log', 'case.journal'})
        outside = self.root / 'outside-runtime'; outside.mkdir()
        (outside / 'secret.journal').write_text('never-export-private')
        shutil.rmtree(runtime); runtime.symlink_to(outside, target_is_directory=True)
        linked = self.capture(destination=self.root / 'linked-runtime')
        self.assertFalse((linked / self.case / 'runtime').exists())
        shutil.rmtree(retained / self.case / 'runtime')
        (retained / self.case / 'runtime').symlink_to(outside, target_is_directory=True)
        rejected = self.root / 'rejected-runtime-export'
        self.driver.export_failed_diagnostics(retained, rejected, self.public)
        self.assertFalse((rejected / self.case / 'runtime').exists())
        self.assertEqual(json.loads((rejected / 'index.json').read_text())['skipped']['unsafe_or_missing_output'], 1)

    def test_runtime_files_share_the_top_level_payload_and_entry_budgets(self):
        (self.out / 'top.log').write_bytes(b'x' * 10)
        runtime = self.out / 'runtime'; runtime.mkdir()
        for name in ('first.log', 'second.journal'):
            (runtime / name).write_bytes(b'x' * 10)
        with patch.object(self.driver, 'DIAGNOSTIC_FILES', 4):
            retained = self.capture(destination=self.root / 'file-limited')
        self.assertEqual(len([p for p in (retained / self.case).rglob('*') if p.is_file()]), 2)
        total = 2 * self.driver.DIAGNOSTIC_INDEX_BYTES + 15
        with patch.object(self.driver, 'DIAGNOSTIC_BYTES', total):
            retained = self.capture(destination=self.root / 'byte-limited')
        self.assertEqual(sum(p.stat().st_size for p in (retained / self.case).rglob('*') if p.is_file()), 15)
        with patch.object(self.driver, 'DIAGNOSTIC_ENTRIES', 1):
            retained = self.capture(destination=self.root / 'entry-limited')
        index = json.loads((retained / 'index.json').read_text())
        self.assertLessEqual(len(index['cases'][0]['logs']), 1)
        self.assertGreaterEqual(index['skipped']['entry_limit'], 1)

    def test_invalid_or_unexecuted_timing_rows_do_not_authorize_collection(self):
        (self.out / 'cache.log').write_text('not authorized')
        for i, row in enumerate(({'case': '../escape.sh', 'exit_code': 23, 'wall_seconds': 1},
                                 {'case': self.case, 'exit_code': 23, 'wall_seconds': 10**1000},
                                 {'case': self.case, 'exit_code': True, 'wall_seconds': 1})):
            public = {'cases': [self.case], 'timings': [row]}
            destination = self.capture(public, self.root / f'invalid-{i}')
            self.assertFalse(destination.exists())



class StageTransportContracts(unittest.TestCase):
    """Real small ZIP/filesystem controls; payload bytes are never executed."""
    def setUp(self):
        import stage_transport
        import download_artifact
        self.stage_transport, self.downloader = stage_transport, download_artifact
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.stage = self.root / 'stage'; self.stage.mkdir()
        self.version = 'release-v1.2.3'
        self.source_sha, self.framework_sha = 'b' * 40, 'a' * 40
        self.units = {u: (u + '-' if u in ('runtime', 'vmlinux') else '') + 'v1.2.3'
                      for u in subject.UNITS}
        environment = patch.dict(os.environ, {'GITHUB_REPOSITORY': 'kuasar-sandbox/kuasar-sandbox',
                                               'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '1'})
        environment.start(); self.addCleanup(environment.stop)
        self.expected = stage_transport.layout(self.version, self.units, 'node-infra-v2')
        for relative in self.expected:
            path = self.stage / relative; path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(('exact fixture file: ' + relative).encode()); path.chmod(0o644)
        (self.stage / 'selection.tsv').write_text(''.join(u + '\t' + self.units[u] + '\n'
                                                        for u in stage_transport.selection.UNITS))
        self.original = {name: stage_transport.file_record(path)
                         for name, path in stage_transport.regular_files(self.stage).items()}
        self.zips = {}
        workbench_rows = []
        for number, arch in enumerate(subject.ARCHES, 1):
            role = 'workbench-' + arch
            directory = self.root / role; directory.mkdir()
            for relative, (owned, member) in self.expected.items():
                if owned == role:
                    shutil.copyfile(self.stage / relative, directory / member)
            self.zips[role] = self.zip(directory, role)
            workbench_rows.append({'name': stage_transport.part_name(role, self.version, '123'),
                                   'database_id': str(number), 'digest': subject.digest(self.zips[role])})
        self.upload = self.root / 'upload'
        self.draft = stage_transport.prepare(self.stage, self.upload, self.version, self.source_sha,
                                            self.framework_sha, 'node-infra-v2', workbench_rows)
        uploaded = {}
        for number, role in enumerate(('common', 'core-x86_64', 'core-aarch64'), 3):
            self.zips[role] = self.zip(self.upload / role, role)
            uploaded[role] = {'id': str(number), 'digest': subject.digest(self.zips[role])}
        self.index = stage_transport.seal(self.upload, uploaded)
        self.zips['metadata'] = self.zip(self.upload / 'metadata', 'metadata')
        self.artifact = stage_transport.metadata_name(self.version, '123')
        self.plan = {
            'schema': 2, 'mode': 'exact-assets', 'framework_sha': self.framework_sha,
            'owners': ['platform'], 'case_files': CASES, 'test_overlays': [], 'test_revisions': test_revisions(),
            'baseline': {'version': self.version, 'sha': self.source_sha, 'delivery': 'node-infra-v2',
                         'staged': True, 'units': {u: {'version': tag, 'sha': 'c' * 40}
                                                  for u, tag in self.units.items()},
                         'assets': [{'name': name.removeprefix('assets/'), 'size': row['size'],
                                     'digest': 'sha256:' + row['sha256']}
                                    for name, row in self.original.items() if name.startswith('assets/')]},
            'lanes': {arch: {'products': [], 'performance': [], 'selection': selection(['platform'], arch)}
                      for arch in subject.ARCHES}}
        subject.check_plan(self.plan)

    def zip(self, directory, label):
        target = self.root / (label + '.zip')
        with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_STORED) as output:
            for path in sorted(directory.rglob('*')):
                if path.is_file():
                    output.write(path, path.relative_to(directory).as_posix())
        return target

    def inputs(self, scope='full', arch=None, suffix=''):
        parts = self.root / ('downloaded-' + scope + (arch or '') + suffix)
        parts.mkdir()
        for role in ('metadata', *self.stage_transport.selected_roles(scope, arch)):
            destination = parts / role; destination.mkdir()
            self.extract(self.zips[role], destination)
        return parts

    def extract(self, archive, destination):
        # Match the existing downloader worker's explicit umask. The unit test
        # invokes its extractor directly; the SSH user's umask is unrelated.
        previous = os.umask(0o022)
        try:
            self.downloader.extract_archive(archive, destination)
        finally:
            os.umask(previous)

    def restore(self, parts, output, scope='full', arch=None, plan=None):
        return self.stage_transport.restore(parts, output, scope, arch, self.artifact,
                                            self.version, self.source_sha, self.framework_sha,
                                            self.plan if plan is None else plan)

    def test_full_reconstruction_preserves_all_twenty_assets_and_metadata(self):
        parts = self.inputs()
        output = self.root / 'restored'
        receipt = self.restore(parts, output)
        self.assertEqual(receipt['asset_files'], 20)
        self.assertEqual({name: self.stage_transport.file_record(path)
                          for name, path in self.stage_transport.regular_files(output).items()}, self.original)
        self.assertEqual({name: self.stage_transport.file_record(path)
                          for name, path in self.stage_transport.regular_files(self.stage).items()}, self.original)

    def test_core_and_workbench_scopes_keep_both_node_formats_and_one_architecture(self):
        for scope, count in (('core', 10), ('workbench', 11)):
            for arch in subject.ARCHES:
                with self.subTest(scope=scope, arch=arch):
                    parts = self.inputs(scope, arch)
                    output = self.root / ('restored-' + scope + arch)
                    receipt = self.restore(parts, output, scope, arch)
                    self.assertEqual(receipt['asset_files'], count)
                    expected = {'platform-' + self.version + '.tar.gz',
                                self.stage_transport.selection.node_infra_deploy_archive(self.version),
                                self.stage_transport.selection.node_infra_archive(self.version, arch),
                                self.stage_transport.selection.node_infra_docker_archive(self.version, arch)}
                    expected |= {subject.archive_name(unit, tag, arch) for unit, tag in self.units.items()}
                    if scope == 'workbench':
                        expected.add(self.stage_transport.selection.workbench_archive(self.version, arch))
                    self.assertEqual(set(subject.tree_files(output / 'assets')), expected)
                    self.assertEqual((output / 'source-inputs.tar').read_bytes(),
                                     (self.stage / 'source-inputs.tar').read_bytes())

    def test_no_workbench_reupload_and_exact_part_identity_requests(self):
        self.assertEqual({p.name for p in self.upload.iterdir()},
                         {'metadata', 'common', 'core-x86_64', 'core-aarch64', 'draft-index.json'})
        rows = {row['role']: row for row in self.index['parts']}
        self.assertEqual([rows['workbench-' + arch]['id'] for arch in subject.ARCHES], ['1', '2'])
        parts = self.inputs()
        output = self.root / 'requests'
        names = self.stage_transport.requests(parts / 'metadata', output, 'full', None, self.artifact,
                                             self.version, self.source_sha, self.framework_sha, self.plan)
        self.assertEqual(len(names), 5)
        for role, row in rows.items():
            expected = json.loads((output / (role + '.json')).read_text())
            self.assertEqual(expected['run_id'], '123')
            self.assertEqual(expected['repository'], 'kuasar-sandbox/kuasar-sandbox')
            self.assertEqual(expected['artifacts'],
                             [{'name': row['name'], 'id': row['id'], 'digest': subject.digest(self.zips[role])}])
        new_files = sum(path.stat().st_size for role in ('common', 'core-x86_64', 'core-aarch64', 'metadata')
                        for path in (self.upload / role).rglob('*') if path.is_file())
        wb_files = sum(row['size'] for row in self.index['files'] if row['role'].startswith('workbench-'))
        self.assertEqual(new_files, sum(row['size'] for row in self.index['files']) - wb_files
                         + (self.upload / 'metadata/stage-index.json').stat().st_size)

    def test_real_metadata_identity_cli_and_legacy_full_layout(self):
        output = self.root / 'step-output'
        environment = dict(os.environ, STAGE_ID='9', STAGE_DIGEST=subject.digest(self.zips['metadata']),
                           GITHUB_OUTPUT=str(output))
        tool = str(Path(self.stage_transport.__file__))
        run = subprocess.run(['python3', '-B', tool, 'metadata-identity', '--artifact', self.artifact],
                             env=environment, capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        identity = output.read_text().strip().removeprefix('identity=')
        expected = self.root / 'metadata-request.json'
        run = subprocess.run(['python3', '-B', tool, 'request-metadata', '--artifact', self.artifact,
                              '--output', str(expected)], env=dict(environment, STAGE_IDENTITY=identity),
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(expected.read_text())['artifacts'][0],
                         {'name': self.artifact, 'id': '9', 'digest': subject.digest(self.zips['metadata'])})
        # The default reusable-workflow format still takes the original full ZIP
        # straight to aggregate-stage; no index or synthetic stage is required.
        legacy = self.root / 'legacy'; legacy.mkdir()
        self.extract(self.zip(self.stage, 'legacy-full'), legacy)
        self.assertEqual({name: self.stage_transport.file_record(path)
                          for name, path in self.stage_transport.regular_files(legacy).items()}, self.original)

    def test_index_rejects_wrong_run_source_attempt_schema_duplicate_or_mixed_architecture(self):
        changes = [
            lambda d: d.update(schema=2),
            lambda d: d.update(repository='kuasar-sandbox/other'),
            lambda d: d.update(run_id='124'),
            lambda d: d.update(producer_attempt=2),
            lambda d: d.update(framework_sha='f' * 40),
            lambda d: d.update(source_sha='f' * 40),
            lambda d: d['parts'].pop(),
            lambda d: d['parts'].__setitem__(1, copy.deepcopy(d['parts'][0])),
            lambda d: d['parts'][1].update(id=d['parts'][0]['id']),
            lambda d: d['files'].__setitem__(1, copy.deepcopy(d['files'][0])),
            lambda d: d['files'][0].update(path='../outside'),
            lambda d: d['files'][0].update(member='../outside'),
            lambda d: d['files'][0].update(role='metadata'),
            lambda d: d['parts'][1].update(name=d['parts'][2]['name']),
        ]
        for number, change in enumerate(changes):
            document = copy.deepcopy(self.index); change(document)
            with self.subTest(number=number), self.assertRaises(ValueError):
                self.stage_transport.validate_index(document, self.artifact, self.version,
                                                    self.source_sha, self.framework_sha, self.plan)
        with patch.dict(os.environ, {'GITHUB_RUN_ATTEMPT': '2'}):
            self.assertEqual(self.stage_transport.validate_index(self.index, self.artifact, self.version,
                              self.source_sha, self.framework_sha, self.plan)['producer_attempt'], 1)

    def test_changed_missing_extra_linked_payload_or_wrong_part_blocks_restore(self):
        for number, mutation in enumerate(('bytes', 'missing', 'extra', 'link', 'part', 'foreign', 'metadata-link')):
            parts = self.inputs('workbench', 'x86_64', str(number))
            core = parts / 'core-x86_64'
            target = next(p for p in sorted(core.rglob('*')) if p.is_file())
            if mutation == 'bytes':
                old = target.read_bytes(); target.write_bytes(b'!' + old[1:])
            elif mutation == 'missing':
                target.unlink()
            elif mutation == 'extra':
                (core / 'foreign').write_text('unselected')
            elif mutation == 'link':
                target.unlink(); target.symlink_to(self.stage / 'selection.tsv')
            elif mutation == 'part':
                shutil.rmtree(core)
            elif mutation == 'foreign':
                (parts / 'core-aarch64').mkdir()
            else:
                meta = parts / 'metadata'; meta.rename(parts.parent / ('metadata-real-' + str(number)))
                meta.symlink_to(parts.parent / ('metadata-real-' + str(number)), target_is_directory=True)
            output = self.root / ('failed-' + str(number))
            with self.subTest(mutation=mutation), self.assertRaises((ValueError, OSError)):
                self.restore(parts, output, 'workbench', 'x86_64')
            self.assertFalse(output.exists())

    def test_plan_asset_digest_or_unit_change_does_not_authorize_restore(self):
        for number, mutate in enumerate((lambda p: p['baseline']['assets'][0].update(digest='sha256:' + '0' * 64),
                                        lambda p: p['baseline'].update(sha='f' * 40))):
            plan = copy.deepcopy(self.plan); mutate(plan)
            parts = self.inputs(suffix='bad-plan-' + str(number))
            output = self.root / ('bad-plan-' + str(number))
            with self.subTest(number=number), self.assertRaises(ValueError):
                self.restore(parts, output, plan=plan)
            self.assertFalse(output.exists())


    def test_existing_modern_deliveries_restore_their_original_complete_sets(self):
        for delivery, count in (('workbench-v1', 15), ('node-infra-v1', 18)):
            with self.subTest(delivery=delivery):
                layout = self.stage_transport.layout(self.version, self.units, delivery)
                stage = self.root / ('stage-' + delivery); stage.mkdir()
                for relative in layout:
                    target = stage / relative; target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(self.stage / relative, target)
                workbench = [{'name': row['name'], 'database_id': row['id'], 'digest': row['digest']}
                             for row in self.index['parts'] if row['role'].startswith('workbench-')]
                upload = self.root / ('upload-' + delivery)
                self.stage_transport.prepare(stage, upload, self.version, self.source_sha,
                                             self.framework_sha, delivery, workbench)
                part_zips = {}
                uploaded = {}
                for number, role in enumerate(('common', 'core-x86_64', 'core-aarch64'), 3):
                    part_zips[role] = self.zip(upload / role, delivery + role)
                    uploaded[role] = {'id': str(number), 'digest': subject.digest(part_zips[role])}
                self.stage_transport.seal(upload, uploaded)
                part_zips['metadata'] = self.zip(upload / 'metadata', delivery + 'metadata')
                for arch in subject.ARCHES:
                    part_zips['workbench-' + arch] = self.zips['workbench-' + arch]
                parts = self.root / ('parts-' + delivery); parts.mkdir()
                for role, archive in part_zips.items():
                    dest = parts / role; dest.mkdir(); self.extract(archive, dest)
                output = self.root / ('restored-' + delivery)
                receipt = self.stage_transport.restore(parts, output, 'full', None, self.artifact,
                                                       self.version, self.source_sha, self.framework_sha)
                self.assertEqual(receipt['asset_files'], count)
                self.assertEqual({name: self.stage_transport.file_record(path)
                                  for name, path in self.stage_transport.regular_files(output).items()},
                                 {name: self.stage_transport.file_record(path)
                                  for name, path in self.stage_transport.regular_files(stage).items()})

    def test_actual_workflow_conditions_select_only_one_transport_and_needed_architecture(self):
        import yaml
        root = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location('stage_workflow_expression',
                                                       root / 'ci/hosted/test-workflows.py')
        workflow = importlib.util.module_from_spec(spec); spec.loader.exec_module(workflow)
        integration = yaml.safe_load((root / '.github/workflows/integration-tests.yml').read_text())['jobs']
        architecture = yaml.safe_load((root / '.github/workflows/integration-architecture.yml').read_text())['jobs']
        for job, scope in ((integration['resolve'], 'full'), (integration['workbench-release'], 'workbench'),
                           (architecture['build'], 'core')):
            for fmt in ('full', 'partitioned-v1', 'unknown'):
                for arch in (('x86_64',) if scope == 'workbench' else subject.ARCHES):
                    context = {'true': True, 'inputs': {'mode': 'exact-assets', 'stage_artifact': 'owned',
                               'stage_format': fmt, 'release_bundle_format': fmt, 'arch': arch},
                               'matrix': {'arch': arch}}
                    targets = [s['with']['path'] for s in job['steps']
                               if 'download-artifact' in s.get('uses', '')
                               and (s.get('with', {}).get('path') == 'aggregate-stage'
                                    or s.get('with', {}).get('path', '').startswith('stage-parts/'))
                               and workflow.expression(s['if'], context)]
                    if fmt == 'full':
                        self.assertEqual(targets, ['aggregate-stage'])
                    elif fmt == 'partitioned-v1':
                        expected = {'stage-parts/metadata', 'stage-parts/common'}
                        arches = subject.ARCHES if scope == 'full' else (arch,)
                        expected |= {'stage-parts/core-' + a for a in arches}
                        if scope != 'core':
                            expected |= {'stage-parts/workbench-' + a for a in arches}
                        self.assertEqual(set(targets), expected)
                        self.assertEqual(len(targets), len(expected))
                    else:
                        self.assertEqual(targets, [])
                        guard = next(s for s in job['steps'] if s.get('name') == 'Validate stage transport format')
                        result = subprocess.run(['bash', '-euc', guard['run']], env=dict(os.environ, STAGE_FORMAT=fmt),
                                                capture_output=True, timeout=5)
                        self.assertNotEqual(result.returncode, 0)

    def test_workflows_pass_the_exact_metadata_binding_and_keep_legacy_defaults(self):
        import yaml
        root = Path(__file__).resolve().parents[2]
        load = lambda name: yaml.safe_load((root / '.github/workflows' / name).read_text())
        aggregate = load('aggregate-release.yml')['jobs']
        integration = load('integration-tests.yml')
        architecture = load('integration-architecture.yml')
        inputs = lambda value: value[True]['workflow_call']['inputs']
        self.assertEqual(inputs(integration)['release_bundle_format']['default'], 'full')
        self.assertEqual(inputs(architecture)['stage_format']['default'], 'full')
        self.assertEqual(aggregate['release-asset-validation']['with']['release_bundle_format'], 'partitioned-v1')
        self.assertEqual(aggregate['release-asset-validation']['with']['release_bundle_identity'],
                         '${{ needs.stage.outputs.artifact_identity }}')
        self.assertEqual(aggregate['stage']['outputs']['artifact_identity'],
                         '${{ steps.stage_identity.outputs.identity }}')
        stage = aggregate['stage']['steps']
        producer = next(step for step in stage if step.get('id') == 'workbench_images')
        self.assertEqual(producer['uses'], './control/.github/actions/download-artifact')
        self.assertEqual(producer['with'],
                         {'pattern': 'workbench-image-*-${{ github.run_id }}', 'path': 'workbench-images'})
        self.assertTrue(any('aggregate-release.sh assemble "$VERSION" inputs/fetched aggregate-stage' in s.get('run', '')
                            for s in stage))
        self.assertTrue(any('release/bind-validation.py aggregate-stage' in s.get('run', '')
                            for s in aggregate['publish']['steps']))
        uploads = [s for s in stage if s.get('uses', '').startswith('actions/upload-artifact@')]
        self.assertEqual({s['with']['path'] for s in uploads},
                         {'stage-upload/common', 'stage-upload/core-x86_64', 'stage-upload/core-aarch64',
                          'stage-upload/metadata'})
        for job, scope in ((integration['jobs']['resolve'], 'full'),
                           (integration['jobs']['workbench-release'], 'workbench'),
                           (architecture['jobs']['build'], 'core')):
            restore = next(s for s in job['steps'] if s.get('name') == 'Reconstruct the existing stage layout')
            self.assertIn('--scope ' + scope, restore['run'])
            self.assertIn("== 'partitioned-v1'", restore['if'])
            legacy = [s for s in job['steps'] if s.get('with', {}).get('path') == 'aggregate-stage'
                      and 'download-artifact' in s.get('uses', '')]
            self.assertEqual(len(legacy), 1)
            self.assertIn("== 'full'", legacy[0]['if'])
            for step in job['steps']:
                if step.get('with', {}).get('path', '').startswith('stage-parts/'):
                    self.assertTrue(step['uses'].endswith('/.github/actions/download-artifact'))
                    self.assertIn('expected-identity', step['with'])
        # Neither the public Workbench execution contract nor source-owner/CI
        # selection is rewritten by this transport-only change.
        qualify = next(s for s in integration['jobs']['workbench-release']['steps']
                       if s.get('name') == 'Qualify staged image isolation and the public offline selection')['run']
        self.assertIn('--cpus 2 --memory-gib 8', qualify)
        self.assertNotIn('--group', qualify)
        self.assertNotIn('--artifact-only', qualify)


if __name__ == "__main__":
    unittest.main()
