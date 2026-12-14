import importlib.machinery
import importlib.util
import json
import os
import platform
import shutil
import hashlib
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

MODULE = Path(__file__).with_name("e2e")
loader = importlib.machinery.SourceFileLoader("e2e_runner", str(MODULE))
spec = importlib.util.spec_from_loader(loader.name, loader)
runner = importlib.util.module_from_spec(spec)
loader.exec_module(runner)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ci/integration"))
from test_fixtures import helper_contract

prepare_spec = importlib.util.spec_from_file_location(
    "prepare_artifacts", ROOT / "ci/integration/prepare-artifacts.py")
prepare = importlib.util.module_from_spec(prepare_spec)
prepare_spec.loader.exec_module(prepare)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.old = runner.CASES
        self.tmp = tempfile.TemporaryDirectory()
        runner.CASES = Path(self.tmp.name)
        for name in ("basic.one.sh", "storage.one.sh", "storage.two.sh"):
            (runner.CASES / name).write_text("#!/bin/sh\n")

    def tearDown(self):
        runner.CASES = self.old
        self.tmp.cleanup()

    def args(self, **kw):
        defaults = dict(suite=[], include=[], exclude=[], all=False)
        defaults.update(kw)
        return type("Args", (), defaults)()

    def test_suite(self):
        self.assertEqual([p.name for p in runner.selected(self.args(suite=["storage"]))],
                         ["storage.one.sh", "storage.two.sh"])

    def test_include_exclude(self):
        args = self.args(include=["*.one.sh"], exclude=["storage.*"])
        self.assertEqual([p.name for p in runner.selected(args)], ["basic.one.sh"])

    def test_unknown_suite_fails(self):
        with self.assertRaises(SystemExit):
            runner.selected(self.args(suite=["missing"]))

    def test_known_but_empty_suite_fails_as_empty_selection(self):
        with self.assertRaisesRegex(SystemExit, "selection contains no cases"):
            runner.selected(self.args(suite=["image"]))

    def test_case_with_unapproved_suite_fails_discovery(self):
        (runner.CASES / "working-set.memory.sh").write_text("#!/bin/sh\n")
        with self.assertRaisesRegex(SystemExit, "unsupported suite in case file"):
            runner.discover()

    def test_all_does_not_hide_unknown_include(self):
        with self.assertRaisesRegex(SystemExit, 'matched no case'):
            runner.selected(self.args(all=True, include=['missing.sh']))

    def test_malformed_case_and_symlink_fail_discovery(self):
        for name, kind in (('case.sh', 'file'), ('basic..sh', 'file'),
                           ('basic.link.sh', 'symlink'), ('basic.dir.sh', 'directory')):
            path = runner.CASES / name
            with self.subTest(name=name):
                if kind == 'file': path.write_text('exit 0\n')
                elif kind == 'symlink': path.symlink_to(runner.CASES / 'basic.one.sh')
                else: path.mkdir()
                with self.assertRaisesRegex(SystemExit, 'invalid case file'):
                    runner.discover()
                if kind == 'directory': path.rmdir()
                else: path.unlink()

    def test_empty_selection_fails(self):
        with self.assertRaises(SystemExit):
            runner.selected(self.args(suite=["basic"], exclude=["basic.*"]))

    def test_run_can_keep_state_outside_prepared_workspace(self):
        with tempfile.TemporaryDirectory(prefix="e2e-prepared-") as directory:
            work = Path(directory) / "prepared"
            run_root = Path(directory) / "state"
            out_root = Path(directory) / "output"
            (work / "bin").mkdir(parents=True)
            (work / "test/e2e/lib").mkdir(parents=True)
            (work / "test/e2e/cases").mkdir()
            (work / "ARCH").write_text(platform.machine() + "\n")
            (runner.CASES / "basic.one.sh").write_text(
                '#!/bin/sh\nset -eu\n'
                f'[ "$E2E_WORKSPACE" = "{work}" ]\n'
                f'[ "$E2E_LIB" = "{work}/test/e2e/lib" ]\n'
                f'[ "$E2E_ARCH" = {platform.machine()} ]\n'
                f'[ "$WORK" = "{run_root}/basic.one.sh" ]\n'
                f'[ "$OUT" = "{out_root}/basic.one.sh" ]\n'
                'printf ok > "$OUT/result"\n')
            shutil.copyfile(runner.CASES / 'basic.one.sh', work / 'test/e2e/cases/basic.one.sh')
            runner.workspace.seal(work, {'helper_contract': helper_contract(names=()), 'helpers': {}, 'arch': platform.machine(), 'prepared_cases': ['basic.one.sh']})
            args = self.args(include=["basic.one.sh"], workdir=str(work), arch=platform.machine(),
                             run_root=str(run_root), out_root=str(out_root), result=None)
            with patch.object(runner.workspace, 'load_images', wraps=runner.workspace.load_images) as load:
                self.assertEqual(runner.cmd_run(args), 0)
                self.assertEqual([path.name for path in load.call_args.kwargs['cases']], ['basic.one.sh'])
            self.assertEqual((out_root / "basic.one.sh/result").read_text(), "ok")
            self.assertFalse((work / "run").exists())
            self.assertFalse((work / "out").exists())

    def test_sandbox_default_disk_state_is_private_per_case(self):
        with tempfile.TemporaryDirectory(prefix='e2e-private-disks-') as directory:
            root = Path(directory)
            work = root / 'prepared'
            (work / 'bin').mkdir(parents=True)
            cases = work / 'test/e2e/cases'
            cases.mkdir(parents=True)
            names = ['basic.one.sh', 'storage.one.sh']
            for name in names:
                (cases / name).write_text(
                    'set -eu\n'
                    'case "$SANDBOX_BASE_ROOT" in "$WORK/"*) ;; *) exit 37 ;; esac\n'
                    '[ ! -e "$SANDBOX_BASE_ROOT/marker" ]\n'
                    'mkdir -p "$SANDBOX_BASE_ROOT"\n'
                    'printf private > "$SANDBOX_BASE_ROOT/marker"\n'
                    'printf "%s" "$SANDBOX_BASE_ROOT" > "$OUT/base-root"\n')
            runner.workspace.seal(work, {'helper_contract': helper_contract(names=()), 'helpers': {}, 'arch': platform.machine(), 'prepared_cases': names})
            args = self.args(all=True, workdir=str(work), arch=platform.machine(),
                             run_root=str(root / 'state'), out_root=str(root / 'output'), result=None)
            host_root = root / 'host-default'
            with patch.dict(os.environ, {'SANDBOX_BASE_ROOT': str(host_root)}):
                self.assertEqual(runner.cmd_run(args), 0)
            destinations = [(root / 'output' / name / 'base-root').read_text() for name in names]
            self.assertEqual(len(set(destinations)), 2)
            self.assertTrue(all(Path(path).is_relative_to(root / 'state') for path in destinations))
            self.assertFalse(host_root.exists())


class RunTemplateCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='run-template-cache-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.work = self.root / 'prepared'
        (self.work / 'bin').mkdir(parents=True)
        self.cases = self.work / 'test/e2e/cases'
        self.cases.mkdir(parents=True)
        self.args = dict(all=True, suite=[], include=[], exclude=[], workdir=str(self.work),
                         arch=platform.machine(), run_root=str(self.root/'run'),
                         out_root=None, result=None, no_template_cache=False)

    def run_cases(self, bodies, **options):
        for name, body in bodies.items():
            (self.cases/name).write_text('set -eu\n'+body)
        runner.workspace.seal(self.work, {'helper_contract': helper_contract(names=()), 'helpers': {}, 'arch':platform.machine(), 'prepared_cases':list(bodies)})
        args = type('Args', (), self.args | options)()
        code = runner.cmd_run(args)
        return code, json.loads((Path(args.run_root)/'out/result.json').read_text())

    def test_shared_only_within_one_run_and_outside_case_cleanup(self):
        bodies = {
            'basic.a.sh': 'printf "%s" "$E2E_TEMPLATE_CACHE_PROVENANCE" > "$E2E_TEMPLATE_CACHE_DIR/marker"\n'
                          'printf owned > "$WORK/private"\nrm "$WORK/private"\nrmdir "$WORK"\n',
            'basic.b.sh': '[ "$(cat "$E2E_TEMPLATE_CACHE_DIR/marker")" = "$E2E_TEMPLATE_CACHE_PROVENANCE" ]\n'
                          'printf "%s" "$E2E_TEMPLATE_CACHE_DIR" > "$OUT/cache"\n',
        }
        foreign=self.root/'foreign'
        foreign.mkdir()
        (foreign/'marker').write_text('unrelated')
        with patch.dict(os.environ, {'E2E_TEMPLATE_CACHE_DIR':str(foreign),'E2E_TEMPLATE_CACHE_PROVENANCE':'forged'}):
            code,report=self.run_cases(bodies)
        self.assertEqual(code,0)
        cache=Path(report['template_cache']['directory'])
        self.assertTrue(cache.is_relative_to(self.root/'run'))
        self.assertFalse(cache.is_relative_to(self.work))
        self.assertEqual(cache.stat().st_mode & 0o777,0o700)
        self.assertEqual((cache/'marker').read_text(),runner.workspace.digest(self.work/'provenance.json'))
        self.assertEqual((foreign/'marker').read_text(),'unrelated')

    def test_second_invocation_never_reuses_a_previous_cache(self):
        (self.cases/'basic.a.sh').write_text('set -eu\n[ ! -e "$E2E_TEMPLATE_CACHE_DIR/marker" ]\ntouch "$E2E_TEMPLATE_CACHE_DIR/marker"\n')
        (self.cases/'basic.b.sh').write_text((self.cases/'basic.a.sh').read_text())
        runner.workspace.seal(self.work, {'helper_contract': helper_contract(names=()), 'helpers': {}, 'arch':platform.machine(),'prepared_cases':['basic.a.sh','basic.b.sh']})
        caches=[]
        for name in ('basic.a.sh','basic.b.sh'):
            args=type('Args',(),self.args | {'all':False,'include':[name]})()
            self.assertEqual(runner.cmd_run(args),0)
            report=json.loads((self.root/'run/out/result.json').read_text())
            caches.append(report['template_cache']['directory'])
        self.assertNotEqual(*caches)

    def test_disabled_clears_ambient_inputs_and_allocates_no_cache(self):
        with patch.dict(os.environ, {'E2E_TEMPLATE_CACHE_DIR':'/foreign','E2E_TEMPLATE_CACHE_PROVENANCE':'forged'}):
            code,report=self.run_cases({'basic.a.sh':'[ -z "${E2E_TEMPLATE_CACHE_DIR:-}" ]\n[ -z "${E2E_TEMPLATE_CACHE_PROVENANCE:-}" ]\n'}, no_template_cache=True)
        self.assertEqual(code,0)
        self.assertEqual(report['template_cache'],{'enabled':False})
        self.assertEqual(list((self.root/'run').glob('.template-cache-*')),[])

    def test_case_failure_is_retained_with_its_cache_identity(self):
        code,report=self.run_cases({'basic.a.sh':'exit 23\n'})
        self.assertEqual(code,1)
        self.assertEqual(report['conclusion'],'failure')
        self.assertEqual(report['timings'][0]['exit_code'],23)
        self.assertTrue(Path(report['template_cache']['directory']).is_dir())


class PreparedRunnerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='e2e-contract-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.release = self.root / 'release'
        self.work = self.root / 'prepared'
        for directory in ('bin', 'test/e2e/cases', 'test/e2e/lib'):
            (self.release / directory).mkdir(parents=True)
        shutil.copyfile(MODULE, self.release / 'test/e2e/e2e')
        shutil.copyfile(MODULE.parent / 'lib/common.sh', self.release / 'test/e2e/lib/common.sh')
        shutil.copyfile(MODULE.parent / 'lib/workspace.py', self.release / 'test/e2e/lib/workspace.py')
        shutil.copyfile(MODULE.parent / 'lib/demo_wheels.py', self.release / 'test/e2e/lib/demo_wheels.py')
        shutil.copyfile(MODULE.parent / 'lib/helper_contract.py', self.release / 'test/e2e/lib/helper_contract.py')
        for name in ('capabilities.py', 'capability_probe.py'):
            shutil.copyfile(MODULE.parent / 'lib' / name, self.release / 'test/e2e/lib' / name)
        helpers = self.release / 'test/e2e/helpers' / platform.machine()
        helpers.mkdir(parents=True)
        self.contract = helper_contract(sha='a' * 40, framework='a' * 40, names=())
        (helpers.parent / 'contract.json').write_text(json.dumps(self.contract))
        (helpers / 'helpers.json').write_text(json.dumps({'schema': 1, 'contract_sha256': prepare.artifacts.identity(self.contract),
                                                        'arch': platform.machine(), 'helpers': {}}))
        (self.release / 'test/e2e/cases/basic.fixture.sh').write_text('exit 0\n')
        (self.release / 'guide').mkdir()
        (self.release / 'guide/quickstart.md').write_text('# User guide\n')
        (self.release / 'workbench').mkdir()
        for name, mode in (('workbench', 0o755), ('README.md', 0o644)):
            path = self.release / 'workbench' / name
            path.write_text('packaged input: ' + name + '\n')
            path.chmod(mode)
        self.args = dict(deps_dir=None, offline=False, suite=[], include=['basic.fixture.sh'], exclude=[], all=False,
                         arch=platform.machine(), release_dir=str(self.release), workdir=str(self.work),
                         run_root=str(self.root / 'run'), out_root=str(self.root / 'out'), result=None)

    def install_test_helpers(self, names):
        # Test-only ELF headers let prepare validate identity/platform; never executed.
        import struct
        root = self.release / 'test/e2e/helpers' / platform.machine()
        metadata = json.loads((root / 'helpers.json').read_text())
        all_names = set(names) | set(metadata['helpers'])
        if all_names & {'usage-probe', 'cgroup-fork-probe'}: all_names.update({'zot', 'usage-probe', 'cgroup-fork-probe'})
        if all_names & {'custom-proxy', 'telemetry-grpc-probe', 'node-ctl-runner-test'}:
            all_names.update({'zot', 'versitygw', 'custom-proxy', 'telemetry-grpc-probe', 'node-ctl-runner-test'})
        self.contract = helper_contract(sha='a' * 40, framework='a' * 40, names=all_names)
        (root.parent / 'contract.json').write_text(json.dumps(self.contract))
        metadata.update(schema=1, contract_sha256=prepare.artifacts.identity(self.contract))
        inventory = runner.workspace.helper_contract.validate(self.contract)
        for name in names:
            header = bytearray(64)
            header[:7] = b'\x7fELF\x02\x01\x01'
            struct.pack_into('<H', header, 18, 62 if platform.machine() == 'x86_64' else 183)
            (root / name).write_bytes(header)
            (root / name).chmod(0o755)
            metadata['framework_sha'] = 'a' * 40
            metadata['test_revisions'] = {'sandboxer': 'a' * 40, 'orchestrator': 'a' * 40}
            metadata['helpers'][name] = {'sha256': runner.workspace.digest(root / name), 'source_sha': 'a' * 40,
                                         'owner': inventory[name]['owner'], 'mode': 0o755, 'size': 64}
        (root / 'helpers.json').write_text(json.dumps(metadata))

    def test_runner_helper_missing_or_wrong_pin_fails_before_preparation(self):
        case = 'orchestrator.lifecycle.sh'
        (self.release / 'test/e2e/cases' / case).write_text('exit 0\n')
        helpers = ['zot', 'versitygw', 'custom-proxy', 'telemetry-grpc-probe']
        self.install_test_helpers(helpers)
        with patch.object(runner.workspace, 'prepare_fixtures') as prepare:
            with self.assertRaisesRegex(ValueError, 'helper inventory differs'):
                runner.cmd_prepare(self.args_with(include=[case]))
        prepare.assert_not_called()
        self.assertFalse(self.work.exists())
        self.install_test_helpers(['node-ctl-runner-test'])
        path = self.release / 'test/e2e/helpers' / platform.machine() / 'helpers.json'
        metadata = json.loads(path.read_text())
        metadata['helpers']['node-ctl-runner-test']['sha256'] = 'b' * 64
        path.write_text(json.dumps(metadata))
        with patch.object(runner.workspace, 'prepare_fixtures') as prepare:
            with self.assertRaisesRegex(ValueError, 'helper checksum mismatch'):
                runner.cmd_prepare(self.args_with(include=[case]))
        prepare.assert_not_called()
        self.assertFalse(self.work.exists())

    def test_runner_helper_environment_is_the_sealed_fixture_path(self):
        selected = {'helper_contract': helper_contract(), 'arch': platform.machine(), 'helpers': {'node-ctl-runner-test': {}}}
        env = runner.workspace.case_environment(self.work, selected, 'orchestrator.lifecycle.sh')
        self.assertEqual(env['NODE_CTL_RUNNER_TEST_BINARY'], str(self.work / 'fixtures/bin/node-ctl-runner-test'))
        self.assertNotIn('NODE_CTL_RUNNER_TEST_BINARY', runner.workspace.case_environment(
            self.work, {'helper_contract': helper_contract(names=()), 'arch': platform.machine()}, 'basic.fixture.sh'))

    def test_missing_selected_helper_fails_before_fixture_work(self):
        case = 'sandbox.cgroup.sh'
        (self.release / 'test/e2e/cases' / case).write_text('exit 0\n')
        self.install_test_helpers(['zot', 'usage-probe'])
        with patch.object(runner.workspace, 'prepare_fixtures') as prepare:
            with self.assertRaisesRegex(ValueError, 'helper inventory differs'):
                runner.cmd_prepare(self.args_with(include=[case]))
        prepare.assert_not_called()
        self.assertFalse(self.work.exists())

    def test_selected_helper_hash_mismatch_fails_before_fixture_work(self):
        case = 'sandbox.cgroup.sh'
        (self.release / 'test/e2e/cases' / case).write_text('exit 0\n')
        self.install_test_helpers(['zot', 'usage-probe', 'cgroup-fork-probe'])
        path = self.release / 'test/e2e/helpers' / platform.machine() / 'helpers.json'
        metadata = json.loads(path.read_text())
        metadata['helpers']['cgroup-fork-probe']['sha256'] = 'b' * 64
        path.write_text(json.dumps(metadata))
        with patch.object(runner.workspace, 'prepare_fixtures') as prepare:
            with self.assertRaisesRegex(ValueError, 'helper checksum mismatch'):
                runner.cmd_prepare(self.args_with(include=[case]))
        prepare.assert_not_called()
        self.assertFalse(self.work.exists())

    def test_unselected_cgroup_helper_is_not_required(self):
        self.assertEqual(runner.cmd_prepare(self.args_with()), 0)
        self.assertNotIn('cgroup-fork-probe', runner.workspace.verify(self.work)['helpers'])

    def test_prepare_preserves_private_native_runtime_bytes_and_modes(self):
        for name, mode in (('bin/run-cluster-ctl', 0o755), ('lib/cluster-ctl/ld.so', 0o755),
                           ('lib/cluster-ctl/libfdb_c.so', 0o644),
                           ('share/licenses/orchestrator/native/runtime.json', 0o644)):
            path = self.release / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture: ' + name)
            path.chmod(mode)
        runner.cmd_prepare(self.args_with())
        for name in ('bin/run-cluster-ctl', 'lib/cluster-ctl/ld.so', 'lib/cluster-ctl/libfdb_c.so',
                     'share/licenses/orchestrator/native/runtime.json'):
            self.assertEqual((self.release / name).read_bytes(), (self.work / name).read_bytes())
            self.assertEqual((self.release / name).stat().st_mode, (self.work / name).stat().st_mode)
        provenance = runner.workspace.verify(self.work)
        self.assertIn('lib/cluster-ctl/libfdb_c.so', provenance['files'])
        (self.work / 'lib/cluster-ctl/libfdb_c.so').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'changed'):
            runner.workspace.verify(self.work)

    def test_source_collection_is_flattened_without_delivering_symlinks(self):
        source = self.release / 'bin' / platform.machine()
        bundle = source / 'cluster-runtime'
        for name in ('bin/cluster-ctl', 'bin/run-cluster-ctl', 'lib/cluster-ctl/libfdb_c.so',
                     'share/licenses/orchestrator/native/runtime.json'):
            path = bundle / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture: ' + name)
        for name in ('cluster-ctl', 'run-cluster-ctl'):
            (source / name).symlink_to('cluster-runtime/bin/' + name)
        runner.cmd_prepare(self.args_with())
        self.assertEqual((self.work / 'bin/cluster-ctl').read_bytes(), (bundle / 'bin/cluster-ctl').read_bytes())
        self.assertEqual((self.work / 'lib/cluster-ctl/libfdb_c.so').read_bytes(),
                         (bundle / 'lib/cluster-ctl/libfdb_c.so').read_bytes())
        self.assertFalse((self.work / 'bin/cluster-runtime').exists())
        self.assertFalse(any(path.is_symlink() for path in self.work.rglob('*')))
        runner.workspace.verify(self.work)

    def test_source_collection_rejects_links_outside_its_product_bundle(self):
        source = self.root / 'source-bin'
        for name in ('bin/cluster-ctl', 'bin/run-cluster-ctl', 'lib/cluster-ctl/libfdb_c.so',
                     'share/licenses/orchestrator/native/runtime.json'):
            path = source / 'cluster-runtime' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        (source / 'cluster-ctl').symlink_to('/etc/passwd')
        (source / 'run-cluster-ctl').symlink_to('cluster-runtime/bin/run-cluster-ctl')
        self.work.mkdir()
        with self.assertRaisesRegex(ValueError, 'unexpected source cluster-ctl link'):
            runner.copy_products(source, self.work)

    def args_with(self, **values):
        return type('Args', (), self.args | values)()

    def test_reprepare_discards_old_source_and_run_records(self):
        self.assertEqual(runner.cmd_prepare(self.args_with()), 0)
        old = runner.workspace.verify(self.work)
        old.update(plan_id='a' * 64, framework_sha='b' * 40, test_revisions={'old': 'source'},
                   baseline={'old': 'release'}, build_context={'old': 'producer'},
                   source_records={'old': 'sha'}, history={'old': 'run'})
        old['products'] = {'fixture': {'sha256': 'c' * 64, 'sources': {'old': 'sha'}, 'origin': 'baseline'}}
        runner.workspace.seal(self.work, old)
        target = self.root / 'prepared-again'
        self.assertEqual(runner.cmd_prepare(self.args_with(release_dir=str(self.work), workdir=str(target))), 0)
        actual = runner.workspace.verify(target)
        self.assertFalse({'plan_id', 'framework_sha', 'test_revisions', 'baseline', 'build_context', 'source_records', 'history'} & set(actual))
        self.assertEqual(actual['products'], {'fixture': {'sha256': 'c' * 64}})

    def test_prepare_and_run_use_only_release_inputs(self):
        case = self.release / 'test/e2e/cases/basic.fixture.sh'
        case.write_text('set -eu\n[ -z "${E2E_IMAGE:-}" ]\n[ -z "${ZOT_BIN:-}" ]\n'
                        '[ "$E2E_LIB" = "$E2E_WORKSPACE/test/e2e/lib" ]\n'
                        'printf prepared > "$OUT/result"\n')
        before = runner.workspace.files(self.release)
        self.assertEqual(runner.cmd_prepare(self.args_with()), 0)
        # An ambient checkout/fixture must never replace the prepared case.
        case.write_text('exit 81\n')
        with patch.dict(os.environ, {'E2E_CASES_DIR': str(case.parent), 'E2E_LIB': '/host/lib',
                                     'E2E_IMAGE': 'host-image', 'ZOT_BIN': '/host/zot'}):
            self.assertEqual(runner.cmd_run(self.args_with()), 0)
        self.assertEqual((self.root / 'out/basic.fixture.sh/result').read_text(), 'prepared')
        report = json.loads((self.root / 'out/result.json').read_text())
        self.assertEqual(report['cases'], ['basic.fixture.sh'])
        self.assertEqual(report['conclusion'], 'success')
        self.assertEqual(report['timings'][0]['exit_code'], 0)
        prepared = runner.workspace.verify(self.work)
        self.assertEqual(prepared['files']['test/e2e/cases/basic.fixture.sh'],
                         before['test/e2e/cases/basic.fixture.sh'])
        self.assertEqual(prepared['files']['guide/quickstart.md'], before['guide/quickstart.md'])
        for name in ('workbench/workbench', 'workbench/README.md'):
            self.assertEqual(prepared['files'][name], before[name])
            self.assertEqual((self.work / name).stat().st_mode & 0o777,
                             (self.release / name).stat().st_mode & 0o777)

    def test_failure_remains_failure_in_return_code_and_result(self):
        (self.release / 'test/e2e/cases/basic.fixture.sh').write_text('exit 23\n')
        runner.cmd_prepare(self.args_with())
        self.assertEqual(runner.cmd_run(self.args_with()), 1)
        report = json.loads((self.root / 'out/result.json').read_text())
        self.assertEqual(report['conclusion'], 'failure')
        self.assertEqual(report['timings'][0]['exit_code'], 23)

    def test_raw_release_records_actual_runtime_init_and_overrides_ambient_identity(self):
        (self.release / 'bin/sandbox-runtime.bundle').write_bytes(b'packaged runtime')
        expected = 'a' * 64
        case = self.release / 'test/e2e/cases/basic.fixture.sh'
        case.write_text('test "$KUASAR_EXPECTED_RUNTIME_INIT_SHA256" = ' + expected + '\n')
        with patch.object(runner.workspace, 'runtime_init_identity', return_value=expected) as reader:
            runner.cmd_prepare(self.args_with())
            self.assertEqual(reader.call_args.args[1], platform.machine())
        with patch.dict(os.environ, {'KUASAR_EXPECTED_RUNTIME_INIT_SHA256': 'wrong ambient digest'}):
            self.assertEqual(runner.cmd_run(self.args_with()), 0)
        self.assertEqual(runner.workspace.verify(self.work)['embedded'], {'init': expected})

    def test_input_tampering_fails_before_case_execution(self):
        runner.cmd_prepare(self.args_with())
        (self.work / 'test/e2e/cases/basic.fixture.sh').write_text('exit 0 # substituted\n')
        with self.assertRaisesRegex(ValueError, 'contents changed'):
            runner.cmd_run(self.args_with())
        self.assertFalse((self.root / 'run').exists())

    def test_case_cannot_modify_prepared_inputs_and_report_pass(self):
        (self.release / 'test/e2e/cases/basic.fixture.sh').write_text('touch "$E2E_WORKSPACE/undeclared"\n')
        runner.cmd_prepare(self.args_with())
        with self.assertRaisesRegex(ValueError, 'contents changed'):
            runner.cmd_run(self.args_with())
        report = json.loads((self.root / 'out/result.json').read_text())
        self.assertEqual(report['conclusion'], 'failure')

    def test_unprepared_case_and_state_under_inputs_fail(self):
        (self.release / 'test/e2e/cases/basic.unprepared.sh').write_text('exit 0\n')
        runner.cmd_prepare(self.args_with())
        with self.assertRaisesRegex(ValueError, 'were not prepared'):
            runner.cmd_run(self.args_with(include=['basic.unprepared.sh']))
        with self.assertRaisesRegex(ValueError, 'outside immutable'):
            runner.cmd_run(self.args_with(run_root=str(self.work / 'run')))

    def test_preparation_rejects_wrong_helper_architecture_before_fixtures(self):
        self.install_test_helpers(['zot'])
        helpers = self.release / 'test/e2e/helpers' / platform.machine()
        header = bytearray((helpers / 'zot').read_bytes())
        struct.pack_into('<H', header, 18, 183 if platform.machine() == 'x86_64' else 62)
        (helpers / 'zot').write_bytes(header)
        metadata = json.loads((helpers / 'helpers.json').read_text())
        metadata['helpers']['zot']['sha256'] = runner.workspace.digest(helpers / 'zot')
        (helpers / 'helpers.json').write_text(json.dumps(metadata))
        with patch.object(runner.workspace, 'prepare_fixtures') as prepare:
            with self.assertRaisesRegex(ValueError, 'ELF architecture mismatch'):
                runner.cmd_prepare(self.args_with())
        prepare.assert_not_called()

    def test_prepare_rejects_host_symlinks(self):
        (self.release / 'bin/host-product').symlink_to('/bin/true')
        with self.assertRaisesRegex(ValueError, 'symlink'):
            runner.cmd_prepare(self.args_with())
        self.assertFalse(self.work.exists())

    def test_prepare_passes_final_workspace_to_fixture_image_loader(self):
        with patch.object(runner.workspace, 'prepare_fixtures', wraps=runner.workspace.prepare_fixtures) as fixtures:
            runner.cmd_prepare(self.args_with())
        staging = fixtures.call_args.args[0]
        self.assertNotEqual(staging, self.work)
        self.assertFalse(staging.exists())
        self.assertEqual(fixtures.call_args.kwargs['prepared_workspace'], self.work)
        runner.workspace.verify(self.work)

    def test_failed_fixture_preparation_leaves_no_prepared_directory(self):
        with patch.object(runner.workspace, 'prepare_fixtures', side_effect=ValueError('failed fixture')):
            with self.assertRaisesRegex(ValueError, 'failed fixture'):
                runner.cmd_prepare(self.args_with())
        self.assertFalse(self.work.exists())
        self.assertFalse(list(self.root.glob('.prepared-prepare-*')))

    def test_public_cli_option_precedence_and_offline_zero_input_preparation(self):
        deps = self.root / 'deps'
        deps.mkdir()
        command = [sys.executable, '-B', str(self.release / 'test/e2e/e2e'), 'prepare',
                   '--release-dir', str(self.release), '--workdir', str(self.work),
                   '--include', 'basic.fixture.sh', '--deps-dir', str(deps), '--offline']
        result = runner.subprocess.run(command, capture_output=True, text=True,
                                       env=os.environ | {'E2E_DEPS_DIR': '/missing', 'E2E_OFFLINE': '0'})
        self.assertEqual(result.returncode, 0, result.stderr)
        runner.workspace.verify(self.work)

    def test_public_environment_alias_fails_offline_before_creating_workspace(self):
        self.install_test_helpers(['zot', 'usage-probe', 'cgroup-fork-probe'])
        (self.release / 'test/e2e/cases/sandbox.fixture.sh').write_text('exit 0\n')
        deps = self.root / 'deps'
        deps.mkdir()
        command = [sys.executable, '-B', str(self.release / 'test/e2e/e2e'), 'prepare',
                   '--release-dir', str(self.release), '--workdir', str(self.work),
                   '--include', 'sandbox.fixture.sh']
        result = runner.subprocess.run(command, capture_output=True, text=True,
                                       env=os.environ | {'E2E_DEPS_DIR': str(deps), 'E2E_OFFLINE': '1'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing offline image: python:3.12-slim', result.stderr)
        self.assertFalse(self.work.exists())
        with self.assertRaisesRegex(ValueError, 'outside deps-dir'):
            runner.cmd_prepare(self.args_with(deps_dir=str(deps), workdir=str(deps / 'prepared')))


class PreparePassThroughTests(unittest.TestCase):
    def test_ci_forwards_cli_and_environment_to_the_public_entry(self):
        for clean in (None, 'sha256:' + 'a' * 64):
            with self.subTest(clean=clean), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                work = root / 'prepared/x86_64'
                deps = root / 'deps'
                deps.mkdir()
                original = {'selection': {'cases': ['sandbox.lifecycle.sh']}, 'files': {}, 'modes': {}}
                def invoke(command, **kwargs):
                    work.mkdir()
                    (work / 'provenance.json').write_text(json.dumps({'prepared_cases': original['selection']['cases']}))
                with patch.object(prepare.artifacts, 'check_plan', return_value='a' * 64), \
                     patch.object(prepare.artifacts, 'compose', return_value=original), patch.object(
                        prepare.artifacts, 'verify_workspace', return_value={'prepared_cases': original['selection']['cases'],
                                                                           'files': {}, 'modes': {}}), patch.object(
                        prepare.subprocess, 'run', side_effect=invoke) as run, patch.object(
                        prepare.execution, 'clean_prepare_command', return_value=['clean-public-prepare']) as clean_command, patch.dict(
                        os.environ, {'E2E_DEPS_DIR': '/wrong-ambient-directory'}):
                    prepare.prepare({'schema': 2}, 'x86_64', root / 'assets', root / 'delta', work, clean, str(deps), True)
                if clean:
                    args = clean_command.call_args.args
                    self.assertEqual(args[-1], str(deps))
                    self.assertIn('--offline', args[-2])
                else:
                    command = run.call_args.args[0]
                    self.assertIn('prepare', command)
                    self.assertEqual(command[command.index('--deps-dir') + 1], str(deps))
                    self.assertIn('--offline', command)

    def test_clean_prepare_mount_is_read_only_and_environment_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            deps = root / 'deps'
            deps.mkdir()
            # Only the existing Docker socket's stat is mocked; this test never runs Docker.
            original_stat = Path.stat
            def stat(path, *args, **kwargs):
                return type('Socket', (), {'st_gid': 999})() if str(path) == '/var/run/docker.sock' else original_stat(path, *args, **kwargs)
            with patch.object(Path, 'stat', stat), patch.dict(os.environ, {'E2E_OFFLINE': '0', 'UNRELATED_SECRET': 'private'}):
                command = prepare.execution.clean_prepare_command('sha256:' + 'a' * 64, root / 'release',
                    root / 'output/x86_64', ['--all', '--offline'], deps)
            self.assertIn(f'type=bind,src={deps},dst=/deps,readonly', command)
            self.assertEqual(command[command.index('--deps-dir') + 1], '/deps')
            self.assertIn('--offline', command)
            self.assertIn('E2E_OFFLINE=0', command)
            self.assertNotIn('--env-file', command)
            self.assertNotIn('UNRELATED_SECRET=private', command)
            for bad in (root / 'missing', root, root / 'output'):
                if bad.name == 'output': bad.mkdir()
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    prepare.execution.clean_prepare_command('sha256:' + 'a' * 64, root / 'release',
                        root / 'output/x86_64', ['--all'], bad)


class GuestFixturePathTests(unittest.TestCase):
    def test_guest_uses_only_normalized_prepared_library(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            normalized = root / "test/e2e/lib/guest-runtime/fixture.py"
            normalized.parent.mkdir(parents=True)
            normalized.write_text("# pinned helper\n")
            self.assertEqual(runner.workspace.fixture_helper(root, "guest-runtime", "fixture.py"), normalized)

    def test_missing_normalized_helper_cannot_use_legacy_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "test/e2e/guest-runtime/fixture.py"
            legacy.parent.mkdir(parents=True)
            legacy.write_text("# old helper\n")
            with self.assertRaisesRegex(ValueError, "missing prepared guest-runtime"):
                runner.workspace.fixture_helper(root, "guest-runtime", "fixture.py")

    def test_normalized_helper_rejects_symlinks_and_directories(self):
        for kind in ("symlink", "dangling", "directory"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                target = root / "old.py"
                target.write_text("# old helper\n")
                helper = root / "test/e2e/lib/guest-runtime/fixture.py"
                helper.parent.mkdir(parents=True)
                if kind == "directory":
                    helper.mkdir()
                else:
                    helper.symlink_to(target if kind == "symlink" else root / "missing")
                with self.assertRaisesRegex(ValueError, "missing prepared guest-runtime"):
                    runner.workspace.fixture_helper(root, "guest-runtime", "fixture.py")


class RuntimeInitIdentityTests(unittest.TestCase):
    def test_reader_hashes_extracted_bytes_and_rejects_invalid_metadata_architecture_and_size(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'bin').mkdir()
            (root / 'bin/sandbox-runtime.bundle').write_bytes(b'fixture')
            payload = bytearray(64)
            payload[:7] = b'\x7fELF\x02\x01\x01'
            struct.pack_into('<H', payload, 18, 62)
            metadata = 'Size: 64 On-disk size: 64 regular file\nUid: 0 Gid: 0 Access: 0755/rwxr-xr-x\n'
            def read(command, **kwargs):
                if '--cat' in command:
                    kwargs['stdout'].write(payload)
                return subprocess.CompletedProcess(command, 0)
            with patch.object(runner.workspace.shutil, 'which', side_effect=lambda name: '/tools/' + name), patch.object(
                    runner.workspace.subprocess, 'run', side_effect=read) as calls, patch.object(
                    runner.workspace.subprocess, 'check_output', return_value=metadata) as info:
                self.assertEqual(runner.workspace.runtime_init_identity(root, 'x86_64'), hashlib.sha256(payload).hexdigest())
                self.assertIn('--extract', calls.call_args_list[0].args[0])
                self.assertIn('--cat', calls.call_args_list[1].args[0])
                with self.assertRaisesRegex(ValueError, 'architecture'):
                    runner.workspace.runtime_init_identity(root, 'aarch64')
                for invalid in (metadata.replace('64 On-disk', '65 On-disk'), metadata.replace('regular file', 'symbolic link'),
                                metadata.replace('Uid: 0', 'Uid: 1')):
                    info.return_value = invalid
                    with self.assertRaises(ValueError):
                        runner.workspace.runtime_init_identity(root, 'x86_64')


if __name__ == "__main__":
    unittest.main()
