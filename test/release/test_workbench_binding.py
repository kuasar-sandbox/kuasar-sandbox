"""Fail-closed stage/validation binding tests; these do not execute images."""
import copy
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'ci/integration'))
import artifacts
import capability_routing
import execution
from test_fixtures import WORKBENCH_CASES, architecture_result, workbench_results, registry_binding, tag_source_plan
spec = importlib.util.spec_from_file_location('workbench_bind_validation', ROOT / 'release/bind-validation.py')
binder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(binder)
capability_spec = importlib.util.spec_from_file_location('binding_capability_fixtures', ROOT / 'ci/integration/test-capability-routing.py')
capability_fixtures = importlib.util.module_from_spec(capability_spec)
capability_spec.loader.exec_module(capability_fixtures)


class BindingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / 'assets').mkdir()
        (self.root / 'workbench').mkdir()
        self.version, self.sha = 'release-v1.2.3', 'b' * 40
        units = {unit: {'version': (unit + '-' if unit in ('runtime', 'vmlinux') else '') + 'v1.2.3',
                        'sha': 'c' * 40} for unit in artifacts.UNITS}
        names = ['platform-' + self.version + '.tar.gz']
        names += [artifacts.archive_name(unit, row['version'], arch) for unit, row in units.items() for arch in artifacts.ARCHES]
        names += ['workbench-' + arch + '-v1.2.3.tar.gz' for arch in artifacts.ARCHES]
        records = []
        for name in names:
            path = self.root / 'assets' / name
            path.write_bytes(('unit-test identity fixture ' + name).encode())
            records.append({'name': name, 'digest': 'sha256:' + artifacts.digest(path), 'size': path.stat().st_size})
        pins = {owner: 'd' * 40 for owner in artifacts.OWNERS if owner != 'platform'}
        self.plan = {'schema': 2, 'mode': 'exact-assets', 'framework_sha': 'a' * 40, 'owners': ['platform'],
            'baseline': {'version': self.version, 'sha': self.sha, 'delivery': 'workbench-v1', 'staged': True,
                         'units': units, 'assets': records}, 'test_revisions': artifacts.release_test_revisions(pins, self.sha),
            'test_overlays': [], 'case_files': WORKBENCH_CASES, 'lanes': {arch: {'products': [], 'performance': [],
                'selection': artifacts.suite_selection(['platform'], arch, WORKBENCH_CASES)} for arch in artifacts.ARCHES}}
        source_records = tag_source_plan(self.plan)
        self.receipts = {}
        for index, arch in enumerate(artifacts.ARCHES, 1):
            name = 'workbench-' + arch + '-v1.2.3.tar.gz'
            path = self.root / 'assets' / name
            self.receipts[arch] = {'arch': arch, 'aggregate_version': self.version, 'source_revision': self.sha,
                'archive': name, 'sha256': artifacts.digest(path), 'image_id': 'sha256:' + str(index) * 64, 'size': path.stat().st_size}
            (self.root / 'workbench' / ('workbench-' + arch + '.json')).write_text(json.dumps(self.receipts[arch]))
        (self.root / 'source-records.json').write_text(json.dumps(source_records))
        (self.root / 'release-notes.md').write_text('Original notes\n')
        self.results = workbench_results(self.plan, self.receipts)
        self.validation = artifacts.collect_results(self.plan, {arch: architecture_result(self.plan, arch) for arch in artifacts.ARCHES})

    def delivery_contract(self, historical=False):
        requirements = {'schema': 1, 'cases': {case: {'sha256': 'a'*64, 'requires': []}
                        for cases in self.plan['case_files'].values() for case in cases}}
        # Keep ordinary hosted ARM cases while one real KVM case uses its Workbench.
        requirements['cases'][self.plan['case_files']['platform'][0]]['requires'] = ['kvm']
        capability_routing.apply(self.plan, requirements)
        capability_routing.bind_execution(self.plan,
            {'framework_sha': self.plan['framework_sha'], 'reference': 'ghcr.io/kuasar-sandbox/workbench:v1.1.9'},
            {'repository': 'kuasar-sandbox/kuasar-sandbox', 'run_id': '42', 'run_attempt': '1'}, self.root)
        if historical:
            self.plan.pop('workbench_qualification')
        self.results = workbench_results(self.plan, self.receipts)
        if historical:
            self.results = self.artifact_only()
        else:
            self.results.pop('aarch64')
        record = self.results['x86_64']
        record.update(qualification_scope='delivery-contract', cases=[],
                      planned_cases=artifacts.workbench_cases(self.plan['case_files'], 'x86_64', native_full=True))
        record.pop('timings')
        record['external_images'] = {name: dict(request, image_id='sha256:' + '6'*64)
            for name, request in artifacts.external_image_requests(record['planned_cases'], 'x86_64').items()}
        architectures = {}
        for arch in artifacts.ARCHES:
            rows = capability_fixtures.result_set(self.plan, arch)
            for row in rows.values():
                if row['execution']['executor'] == 'workbench-system':
                    row['execution']['image_id'] = self.receipts[arch]['image_id']
                    if row['environment']['kind'] == 'workbench-system':
                        row['environment']['image_id'] = self.receipts[arch]['image_id']
            architectures[arch] = artifacts.collect_shard_results(self.plan, arch, rows)
        self.validation = artifacts.collect_results(self.plan, architectures)

    def test_delivery_producer_prepares_and_checks_isolation_without_repeating_product_cases(self):
        spec = importlib.util.spec_from_file_location('delivery_producer', ROOT / 'workbench/test-release.py')
        producer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(producer)
        task = self.root / 'delivery-task'
        state = task / 'instances/offline'
        receipt = dict(self.receipts['x86_64'], compression_seconds=.1)
        commands, routes = [], []
        def invoke(command, **options):
            commands.append(list(map(str, command)))
            if 'run' in command:
                raise AssertionError('delivery controller must not repeat product E2E')
            if 'start' in command:
                (state / 'output').mkdir(parents=True)
                (state / 'instance.json').write_text(json.dumps(dict(
                    id='owned-instance', network_id='owned-network', container_id='owned-container', preflight={})))
            return None
        def output(command, **options):
            if command[0] == 'git': return self.plan['framework_sha']
            if 'head' in command:
                cases = artifacts.workbench_cases(self.plan['case_files'], 'x86_64', native_full=True)
                return json.dumps({'images': {name: dict(request, image_id='sha256:' + '6'*64)
                    for name, request in artifacts.external_image_requests(cases, 'x86_64').items()}}) + '\n'
            if 'ip' in command:
                routes.append(True)
                return '' if len(routes) == 1 else 'default via owned bridge\n'
            return ''
        def inspect(kind, name):
            if kind == 'image': return {'Id': receipt['image_id']}
            return {'Id': 'owned-network', 'Labels': {producer.launcher.LABEL: 'owned-instance'}}
        with patch.object(producer.platform, 'machine', return_value='x86_64'), \
             patch.object(producer.workbench_assets, 'validate', return_value=receipt), \
             patch.object(producer.artifacts, 'unpack'), \
             patch.object(producer.subprocess, 'run', side_effect=invoke), \
             patch.object(producer.subprocess, 'check_output', side_effect=output), \
             patch.object(producer.launcher, 'docker'), \
             patch.object(producer.launcher, 'inspect', side_effect=inspect), \
             patch.object(producer.launcher, 'diagnostics'), \
             patch.object(producer, 'host_output', return_value='0'), \
             patch.object(producer.lifecycle, 'exercise', return_value={'complete': True, 'image': receipt['image_id']}) as isolation:
            result = producer.qualify(self.plan, self.root, task, 2, 8)
        self.assertEqual(result['qualification_scope'], 'delivery-contract')
        self.assertEqual(result['cases'], [])
        self.assertNotIn('timings', result)
        self.assertEqual(sum('prepare' in command for command in commands), 1)
        self.assertEqual(sum('cleanup' in command for command in commands), 1)
        self.assertEqual(result['planned_cases'], artifacts.workbench_cases(self.plan['case_files'], 'x86_64', native_full=True))
        self.assertTrue(result['offline'])
        isolation.assert_called_once()

    def test_external_image_contents_are_bound_even_when_mutable_tags_match(self):
        self.delivery_contract()
        expected = self.results['x86_64']['external_images']
        self.assertIn('python', expected)
        self.assertEqual(expected['python']['reference'], 'python:3.12-slim')
        for mutation in ('different-content', 'missing', 'extra'):
            validation = copy.deepcopy(self.validation)
            for row in validation['architectures']['x86_64']['shards'].values():
                if mutation == 'different-content': row['external_images']['python']['image_id'] = 'sha256:' + '9'*64
                elif mutation == 'missing': row.pop('external_images')
                else: row['external_images']['unselected'] = dict(expected['python'])
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                binder.verify_stage(self.root, self.plan, validation, self.results)
        del self.results['x86_64']['external_images']
        with self.assertRaises(ValueError):
            binder.verify_stage(self.root, self.plan, self.validation, self.results)

    def test_product_result_records_verified_image_contents_not_save_archive_encoding(self):
        self.delivery_contract()
        expected = self.results['x86_64']['external_images']
        images = {name: dict(row, archive=name+'.tar', sha256='7'*64, owner='platform') for name, row in expected.items()}
        provenance = {'images': images}
        (self.root / 'provenance.json').write_text(json.dumps(provenance))
        result = execution.result_record(self.plan, 'x86_64', provenance, self.root)
        self.assertEqual(result['external_images'], expected)
        images['python']['sha256'] = '8'*64
        self.assertEqual(execution.result_record(self.plan, 'x86_64', provenance, self.root)['external_images'], expected)
        images['python']['image_id'] = 'sha256:' + '9'*64
        self.assertNotEqual(execution.result_record(self.plan, 'x86_64', provenance, self.root)['external_images'], expected)
        images['python']['platform'] = 'linux/arm64'
        with self.assertRaisesRegex(ValueError, 'reference/platform'):
            execution.result_record(self.plan, 'x86_64', provenance, self.root)

    def test_product_execution_qualifies_the_same_delivery_image_without_a_second_run(self):
        self.delivery_contract()
        self.assertEqual(binder.verify_stage(self.root, self.plan, self.validation, self.results), self.results)
        self.assertEqual(self.results['x86_64']['cases'], [])
        self.assertNotIn('timings', self.results['x86_64'])
        self.assertEqual(self.results['x86_64']['planned_cases'], self.validation['architectures']['x86_64']['selection']['cases'])

    def test_historical_delivery_stage_keeps_its_original_arm_record(self):
        self.delivery_contract(historical=True)
        self.assertEqual(binder.verify_stage(self.root, self.plan, self.validation, self.results), self.results)
        del self.results['aarch64']
        with self.assertRaisesRegex(ValueError, 'architecture results'):
            binder.verify_stage(self.root, self.plan, self.validation, self.results)

    def test_arm_product_execution_replaces_the_archive_only_job_without_weakening_acceptance(self):
        self.delivery_contract()
        self.assertEqual(set(self.results), {'x86_64'})
        self.assertEqual(binder.verify_stage(self.root, self.plan, self.validation, self.results), self.results)
        for mutation in ('missing', 'failure', 'native', 'image', 'reference', 'source', 'environment'):
            validation = copy.deepcopy(self.validation)
            arch = validation['architectures']['aarch64']
            name = next(name for name, row in arch['shards'].items()
                        if row['execution']['executor'] == 'workbench-system')
            row = arch['shards'][name]
            if mutation == 'missing': arch['shards'].pop(name)
            elif mutation == 'failure': row['timings'][0]['exit_code'] = 97
            elif mutation == 'native': row['execution']['executor'] = 'native'
            elif mutation == 'image': row['execution']['image_id'] = 'sha256:' + '9'*64
            elif mutation == 'reference': row['execution']['reference'] = 'ghcr.io/kuasar-sandbox/workbench:v1.1.9'
            elif mutation == 'source': arch['test_revisions']['platform']['sha'] = '9'*40
            else: row['environment'] = {'kind': 'native-host'}
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                binder.verify_stage(self.root, self.plan, validation, self.results)
        receipt = self.root / 'workbench/workbench-aarch64.json'
        data = json.loads(receipt.read_text()); data['image_id'] = 'sha256:' + '9'*64
        receipt.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'staged image receipt'):
            binder.verify_stage(self.root, self.plan, self.validation, self.results)

    def test_delivery_contract_alone_cannot_authorize_product_acceptance(self):
        self.delivery_contract()
        with self.assertRaisesRegex(ValueError, 'requires exact product execution'):
            artifacts.check_workbench_results(self.version, self.sha, self.results,
                expected_assets=self.results['x86_64']['input_assets'], case_files=self.plan['case_files'], plan=self.plan)

    def test_delivery_contract_rejects_missing_failed_native_or_other_image_product_execution(self):
        self.delivery_contract()
        for mutation in ('missing', 'failure', 'native', 'image', 'reference', 'source', 'environment'):
            validation = copy.deepcopy(self.validation)
            arch = validation['architectures']['x86_64']
            name = next(name for name, row in arch['shards'].items() if row['environment']['kind'] == 'workbench-system')
            row = arch['shards'][name]
            if mutation == 'missing': arch['shards'].pop(name)
            elif mutation == 'failure': row['timings'][0]['exit_code'] = 97
            elif mutation == 'native': row['execution']['executor'] = 'native'
            elif mutation == 'image': row['execution']['image_id'] = 'sha256:' + '9'*64
            elif mutation == 'reference': row['execution']['reference'] = 'ghcr.io/kuasar-sandbox/workbench:v1.1.9'
            elif mutation == 'source': arch['test_revisions']['platform']['sha'] = '9'*40
            else: row['environment'] = {'kind': 'native-host'}
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                binder.verify_stage(self.root, self.plan, validation, self.results)

    def test_joint_acceptance_keeps_offline_preparation_isolation_and_no_false_runtime_claims(self):
        self.delivery_contract()
        for key, value in [('offline', False), ('planned_cases', []), ('cases', ['basic.demo.sh']),
                           ('timings', []), ('isolation', {'complete': False}), ('provenance_sha256', '')]:
            results = copy.deepcopy(self.results)
            results['x86_64'][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                binder.verify_stage(self.root, self.plan, self.validation, results)

    def test_byte_bound_joint_results_preserve_assets_and_notes(self):
        before = artifacts.tree_files(self.root / 'assets')
        binder.bind(self.root, self.plan, self.validation, self.results)
        self.assertEqual(artifacts.tree_files(self.root / 'assets'), before)
        self.assertEqual((self.root / 'release-notes.md').read_text(), 'Original notes\n')
        self.assertEqual(binder.verify_stage(self.root, self.plan, self.validation, self.results), self.results)
        (self.root / 'assets' / next(iter(before))).write_bytes(b'changed after acceptance')
        with self.assertRaisesRegex(ValueError, 'publisher bytes differ'):
            binder.bind(self.root, self.plan, self.validation, self.results)

    def test_oversized_publication_preserves_original_notes_and_fails(self):
        notes = self.root / 'release-notes.md'
        original = 'x' * (binder.publication_body.MAX_CHARACTERS + 1)
        notes.write_text(original)
        with self.assertRaisesRegex(ValueError, 'must not be truncated'):
            binder.bind(self.root, self.plan, self.validation, self.results)
        self.assertEqual(notes.read_text(), original)

    def native_full(self):
        results = copy.deepcopy(self.results)
        for arch, record in results.items():
            cases = artifacts.workbench_cases(self.plan['case_files'], arch, native_full=True)
            record.update(qualification_scope='native-full', cases=cases,
                          timings=[{'case': case, 'exit_code': 0, 'wall_seconds': .1} for case in cases])
        return results

    def test_native_full_has_equal_public_case_sets_without_changing_hosted_arm(self):
        results = self.native_full()
        self.assertEqual(results['aarch64']['cases'], results['x86_64']['cases'])
        self.assertIn('orchestrator.exec.sh', results['aarch64']['cases'])
        self.assertNotIn('storage.obs.sh', results['aarch64']['cases'])
        self.assertNotIn('orchestrator.exec.sh', self.plan['lanes']['aarch64']['selection']['cases'])
        binder.bind(self.root, self.plan, self.validation, results)

    def test_old_system_and_artifact_evidence_cannot_be_relabelled_native_full(self):
        for results in (copy.deepcopy(self.results), self.artifact_only()):
            results['aarch64']['qualification_scope'] = 'native-full'
            with self.assertRaises(ValueError):
                binder.bind(self.root, self.plan, self.validation, results)

    def test_native_full_rejects_missing_case_failure_or_missing_native_preflight(self):
        for mutation in ('omit', 'fail', 'preflight'):
            results = self.native_full()
            record = results['aarch64']
            if mutation == 'omit':
                record['cases'].pop()
                record['timings'].pop()
            elif mutation == 'fail':
                record['timings'][0]['exit_code'] = 1
            else:
                record['preflight'] = {}
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                binder.bind(self.root, self.plan, self.validation, results)

    def test_missing_arch_input_or_declared_asset_never_becomes_history(self):
        for name in ('workbench-aarch64-v1.2.3.tar.gz', artifacts.archive_name('connector', 'v1.2.3', 'aarch64')):
            broken = copy.deepcopy(self.plan)
            broken['baseline']['assets'] = [row for row in broken['baseline']['assets'] if row['name'] != name]
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'complete declared assets'):
                artifacts.check_plan(broken)
        with self.assertRaisesRegex(ValueError, 'required workbench architecture'):
            binder.bind(self.root, self.plan, self.validation, {'x86_64': self.results['x86_64']})

    def test_administrator_execution_needs_no_host_policy_observation(self):
        for record in self.results.values():
            self.assertNotIn('host_apparmor_enabled', record)
            self.assertNotIn('apparmor', record)
        binder.bind(self.root, self.plan, self.validation, self.results)

    def test_incomplete_or_mismatched_system_evidence_cannot_publish(self):
        mutations = [('preparation_network', 'bridge'), ('execution_network', 'none'), ('offline', False), ('empty_private_daemon', False), ('conclusion', 'skipped'),
                     ('cases', []), ('timings', []), ('image_id', 'sha256:' + '0' * 64),
                     ('input_assets', {}), ('source_revision', 'e' * 40), ('preflight', {}),
                     ('disk', {}), ('size', 2 * 1024**3),
                     ('provenance_sha256', ''), ('compression_seconds', -1), ('import_seconds', float('nan')), ('start_seconds', True), ('isolation', {'complete': False})]
        for key, value in mutations:
            broken = copy.deepcopy(self.results); broken['aarch64'][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                binder.bind(self.root, self.plan, self.validation, broken)
            self.assertEqual((self.root / 'release-notes.md').read_text(), 'Original notes\n')

    def artifact_only(self, arch='aarch64'):
        results = copy.deepcopy(self.results)
        record = results[arch]
        record['qualification_scope'] = 'artifact-only'
        record['planned_cases'] = record['cases']
        record['cases'] = []
        for key in ('offline', 'empty_private_daemon', 'isolation', 'preflight', 'apparmor',
                    'timings', 'provenance_sha256', 'start_seconds', 'preparation_network', 'execution_network'):
            record.pop(key, None)
        return results

    def test_explicit_hosted_arm_artifacts_bind_without_claiming_system_execution(self):
        results = self.artifact_only()
        checked = binder.verify_stage(self.root, self.plan, self.validation, results)
        binder.bind(self.root, self.plan, self.validation, results)
        self.assertEqual(checked['aarch64']['cases'], [])
        self.assertEqual(checked['aarch64']['qualification_scope'], 'artifact-only')
        self.assertEqual(checked['x86_64']['qualification_scope'], 'system')
        self.assertEqual((self.root / 'release-notes.md').read_text(), 'Original notes\n')

    def test_artifact_scope_is_never_inferred_or_accepted_as_system_proof(self):
        for key, value in [('qualification_scope', None), ('qualification_scope', 'system'),
                           ('imported_image_id', 'sha256:' + '0' * 64), ('release_inputs_verified', False),
                           ('planned_cases', []), ('cases', ['sandbox.lifecycle.sh']),
                           ('offline', True), ('preflight', {}), ('timings', [])]:
            results = self.artifact_only()
            results['aarch64'][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                binder.bind(self.root, self.plan, self.validation, results)
        with self.assertRaisesRegex(ValueError, 'qualification scope'):
            binder.bind(self.root, self.plan, self.validation, self.artifact_only('x86_64'))

    def test_framework_and_test_provenance_remain_required(self):
        for key, value in [('plan_id', '0' * 64), ('framework_sha', 'e' * 40), ('test_revisions', {})]:
            broken = copy.deepcopy(self.results); broken['x86_64'][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'provenance differs'):
                binder.bind(self.root, self.plan, self.validation, broken)

    def test_node_infra_delivery_requires_empty_private_podman_and_quadlet_evidence(self):
        record = copy.deepcopy(self.results['x86_64'])
        expected = dict(record['input_assets'])
        expected['node-infra-deploy-' + self.version + '.tar.gz'] = 'sha256:' + '1' * 64
        record['input_assets'] = expected
        def check():
            return artifacts.check_workbench_record(self.version, self.sha, record,
                arch='x86_64', expected_assets=expected, case_files=self.plan['case_files'])
        with self.assertRaisesRegex(ValueError, 'empty private Podman'):
            check()
        record['empty_private_podman'] = True
        with self.assertRaisesRegex(ValueError, 'delegated Quadlet'):
            check()
        record['preflight']['podman'] = {'graphroot': '/var/lib/containers/storage',
            'runroot': '/run/containers/storage', 'driver': 'overlay', 'rootless': False, 'cgroup_version': 'v2'}
        record['preflight']['quadlet'] = {'delegation': 'split'}
        check()
        record['preflight']['podman']['graphroot'] = '/shared'
        with self.assertRaisesRegex(ValueError, 'private rootful Podman'):
            check()


if __name__ == '__main__':
    unittest.main()
