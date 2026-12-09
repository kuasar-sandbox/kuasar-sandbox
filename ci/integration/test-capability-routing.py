#!/usr/bin/env python3
"""Requirements, allocation and complete-result boundary regressions."""
import concurrent.futures
import threading
import time
import copy
import argparse
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import subprocess
from unittest.mock import Mock, patch

import yaml

import artifacts
import capability_routing as routing
import execution_images
from test_fixtures import CASES, helper_contract

capabilities = artifacts.capabilities_module()


def fixture(*, historical=True):
    helper = helper_contract(sha='d' * 40, framework='d' * 40)
    plan = {'schema': 3, 'mode': 'source', 'framework_sha': 'a' * 40, 'baseline': {},
            'case_files': copy.deepcopy(CASES), 'owners': ['platform'],
            'test_overlays': list(artifacts.OWNERS),
            'test_revisions': artifacts.release_test_revisions({owner: 'd' * 40 for owner in artifacts.OWNERS if owner != 'platform'}, 'd' * 40),
            'helper_contract': helper,
            'run_inputs': {owner: copy.deepcopy(row['source']) for owner, row in helper['owners'].items()},
            'lanes': {arch: {'products': [], 'performance': ['working-set-smoke'] if arch == 'x86_64' else [],
                            'selection': artifacts.suite_selection(['platform'], arch, CASES)} for arch in artifacts.ARCHES}}
    contract = {'schema': 1, 'cases': {name: {'sha256': 'b' * 64, 'requires': []}
                                     for names in CASES.values() for name in names}}
    contract['cases']['basic.demo.sh']['requires'] = ['kvm']
    config = routing.read_config()
    with patch.object(routing, 'read_config', return_value=config):
        routing.apply(plan, contract)
    if historical:
        # Existing regression fixtures also exercise saved schema-4 plans.
        plan.pop('runner_policy', None)
        for arch, lane in plan['lanes'].items():
            lane['selection'] = artifacts.plan_suite_selection(plan, arch, native_full=True)
            lane['groups'] = routing.allocate(arch, lane['selection'], contract, config)
    plan['execution_run'] = {'repository': 'kuasar-sandbox/kuasar-sandbox', 'run_id': '1', 'run_attempt': '2'}
    plan['execution_images'] = {arch: {'reference': 'ghcr.io/kuasar-sandbox/workbench:v1.2.3'} for arch in artifacts.ARCHES}
    return plan


def result_set(plan, arch):
    import sys
    sys.path.insert(0, str(artifacts.ROOT / 'test/e2e/lib'))
    import capability_probe
    results = {}
    for name, group in plan['lanes'][arch]['groups'].items():
        profile = plan['runner_configuration']['value']['profiles'][group['profile']]
        runner = dict(plan['execution_run'], job='e2e', name='fixture-runner', os='Linux',
                      arch='ARM64' if arch == 'aarch64' else 'X64',
                      environment='github-hosted' if profile['public'] else 'self-hosted')
        clean = {'kind': 'clean-container', 'verified': True, 'compilers': [], 'component_source_trees': [],
                 'image_id': 'sha256:' + 'f' * 64}
        receipt = {'profile': group['profile'], 'executor': profile['executor'], 'runner': runner,
                   'configuration_sha256': plan['runner_configuration']['sha256']}
        if profile['executor'] == 'workbench-system':
            receipt['image_id'] = 'sha256:' + 'e' * 64
            receipt['reference'] = plan['execution_images'][arch]['reference']
        results[name] = {'arch': arch, 'plan_id': artifacts.identity(plan), 'shard': name, 'cases': group['cases'],
                         'conclusion': 'success', 'execution': receipt,
                         'capabilities': {cap: capability_probe.OPERATIONS[cap] for cap in group['requires']},
                         'environment': clean if group['runtime'] == 'runtime-only' else (
                             {'kind': 'workbench-system', 'image_id': receipt['image_id']}
                             if profile['executor'] == 'workbench-system' else {'kind': 'native-host'}),
                         'preparation_environment': clean, 'test_revisions': plan['test_revisions'],
                         'provenance_sha256': 'd' * 64,
                         'timings': [{'case': case, 'exit_code': 0, 'wall_seconds': 1} for case in group['cases']]}
    if arch == 'x86_64' and plan['execution_images'][arch].get('kind') == execution_images.STAGED:
        images = {name: dict(request, image_id='sha256:' + '6'*64)
                  for name, request in artifacts.external_image_requests(plan['lanes'][arch]['selection']['cases'], arch).items()}
        for row in results.values():
            row['external_images'] = copy.deepcopy(images)
    return results


class StagedExecutionImages(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'workbench').mkdir()
        (self.root / 'assets').mkdir()
        self.plan = {'mode': 'exact-assets', 'execution_run': {'run_id': '42'},
                     'baseline': {'staged': True, 'version': 'release-v1.2.3', 'sha': 'a'*40, 'assets': []}}
        for index, arch in enumerate(artifacts.ARCHES, 1):
            name = f'workbench-{arch}-v1.2.3.tar.gz'
            path = self.root / 'assets' / name
            path.write_bytes(('immutable image ' + arch).encode())
            receipt = dict(arch=arch, archive=name, sha256=artifacts.digest(path), size=path.stat().st_size,
                           image_id='sha256:' + str(index)*64, aggregate_version='release-v1.2.3', source_revision='a'*40)
            (self.root / 'workbench' / f'workbench-{arch}.json').write_text(json.dumps(receipt))
            self.plan['baseline']['assets'].append(dict(name=name, size=receipt['size'], digest='sha256:' + receipt['sha256']))

    def test_same_daemon_imports_once_and_still_checks_original_archive(self):
        images = execution_images.from_stage(self.plan, self.root)
        for arch, image in images.items():
            loaded, loads = set(), []
            def docker(command, **kwargs):
                if command[1] == 'info': return subprocess.CompletedProcess(command, 0, 'daemon-one')
                if command[1] == 'load':
                    loads.append(command)
                    loaded.add(image['image_id'])
                    return subprocess.CompletedProcess(command, 0)
                present = image['image_id'] in loaded
                return subprocess.CompletedProcess(command, 0 if present else 1, image['image_id'] if present else '')
            with patch.object(execution_images, 'LOCK_ROOT', self.root), \
                 patch.object(execution_images.subprocess, 'run', side_effect=docker):
                for _ in range(2):
                    self.assertEqual(execution_images.load_staged(self.plan, arch, image, self.root / 'assets'), image['image_id'])
            self.assertEqual(loads, [['docker', 'load', '-i', str(self.root / 'assets' / image['archive'])]])

    def test_eight_groups_share_only_the_first_import_and_retry_after_image_removal(self):
        arch = 'aarch64'
        image = execution_images.from_stage(self.plan, self.root)[arch]
        loaded, loads = threading.Event(), []
        barrier = threading.Barrier(8)
        def docker(command, **kwargs):
            if command[1] == 'info': return subprocess.CompletedProcess(command, 0, 'shared-daemon')
            if command[1] == 'load':
                loads.append(command)
                time.sleep(.03)
                loaded.set()
                return subprocess.CompletedProcess(command, 0)
            present = loaded.is_set()
            return subprocess.CompletedProcess(command, 0 if present else 1, image['image_id'] if present else '')
        def group(_):
            barrier.wait(5)
            return execution_images.load_staged(self.plan, arch, image, self.root / 'assets')
        with patch.object(execution_images, 'LOCK_ROOT', self.root), \
             patch.object(execution_images.subprocess, 'run', side_effect=docker):
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as workers:
                self.assertEqual(list(workers.map(group, range(8))), [image['image_id']] * 8)
            self.assertEqual(len(loads), 1)
            loaded.clear()
            execution_images.load_staged(self.plan, arch, image, self.root / 'assets')
            self.assertEqual(len(loads), 2)
        # Another daemon has its own lock even for the same immutable image.
        with patch.object(execution_images, 'LOCK_ROOT', self.root):
            with execution_images.import_lock('other-daemon', image['image_id']): pass
        self.assertEqual(len(list(self.root.glob('kuasar-workbench-import-*.lock'))), 2)

    def test_altered_transport_is_rejected_before_docker(self):
        image = execution_images.from_stage(self.plan, self.root)['x86_64']
        (self.root / 'assets' / image['archive']).write_bytes(b'other image')
        with patch.object(execution_images.subprocess, 'run') as docker, self.assertRaisesRegex(ValueError, 'transport bytes'):
            execution_images.load_staged(self.plan, 'x86_64', image, self.root / 'assets')
        docker.assert_not_called()

    def test_changed_selection_identity_is_rejected_before_import(self):
        image = execution_images.from_stage(self.plan, self.root)['x86_64']
        for key, value in [('archive', '../other.tar.gz'), ('sha256', '0'*64), ('size', 1),
                           ('aggregate_version', 'release-v2.0.0'), ('source_revision', 'b'*40),
                           ('artifact', 'workbench-image-x86_64-43'), ('image_id', 'not-an-image')]:
            broken = dict(image, **{key: value})
            with self.subTest(key=key), patch.object(execution_images.subprocess, 'run') as docker, self.assertRaises(ValueError):
                execution_images.load_staged(self.plan, 'x86_64', broken, self.root / 'assets')
            docker.assert_not_called()

    def test_source_plan_cannot_claim_a_staged_release_image(self):
        self.plan['mode'] = 'source'
        with self.assertRaisesRegex(ValueError, 'admitted aggregate'):
            execution_images.from_stage(self.plan, self.root)

    def test_current_x86_uses_workbench_and_historical_native_profiles_remain_readable(self):
        config = routing.read_config()
        self.assertEqual(config['profiles']['hosted-x86']['executor'], 'workbench-system')
        config['profiles']['hosted-x86']['executor'] = 'native'
        routing.validate_config(config)
        config['profiles']['hosted-arm']['executor'] = 'workbench-system'
        with self.assertRaisesRegex(ValueError, 'hosted execution'):
            routing.validate_config(config)


class Requirements(unittest.TestCase):
    def test_static_header(self):
        self.assertEqual(capabilities.parse(b'#!/bin/bash\n# e2e-requires: ["tun","kvm"]\nexit 0\n'), ['kvm', 'tun'])
        self.assertEqual(capabilities.parse(b'# e2e-requires: []\n'), [])
        self.assertIsNone(capabilities.parse(b'#!/bin/bash\nexit 0\n', required=False))

    def test_invalid_or_missing_is_never_empty(self):
        for text in ('', '# e2e-requires: ["kvm","kvm"]', '# e2e-requires: ["typo"]',
                     '# e2e-requires: {}', '# e2e-requires: [1]', '# e2e-requires: $(touch /tmp/never)',
                     '# e2e-requires: []\n# e2e-requires: []', 'true\n# e2e-requires: []',
                     ' # e2e-requires: []', '# e2e-requires: ["kvm",]'):
            with self.subTest(text=text), self.assertRaises((ValueError, json.JSONDecodeError)):
                capabilities.parse(text.encode())

    def test_owner_generation_and_auto_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            roots = {owner: Path(directory) / owner for owner in artifacts.OWNERS}
            files = {owner: ['basic.' + owner + '.sh'] for owner in roots}
            for owner, root in roots.items():
                e2e = root / ('test/e2e/platform' if owner == 'platform' else 'test/e2e')
                (e2e / 'cases').mkdir(parents=True)
                (e2e / 'lib').mkdir()
                (e2e / 'cases' / files[owner][0]).write_text('#!/bin/bash\n')
            self.assertIsNone(capabilities.discover(roots, files))
            for owner, root in roots.items():
                e2e = root / ('test/e2e/platform' if owner == 'platform' else 'test/e2e')
                (e2e / 'lib/requirements.json').write_text('{"schema":1}')
                (e2e / 'cases' / files[owner][0]).write_text('#!/bin/bash\n# e2e-requires: []\n')
                if owner != 'platform':
                    with self.assertRaisesRegex(ValueError, 'mixed'):
                        capabilities.discover(roots, files)
            initial = capabilities.discover(roots, files)
            target = roots['connector'] / 'test/e2e/cases/network.new.sh'
            target.write_text('#!/bin/bash\n# e2e-requires: ["tun"]\n')
            files['connector'].append(target.name)
            changed = capabilities.discover(roots, files)
            self.assertEqual(changed['cases'][target.name]['requires'], ['tun'])
            target.write_text('#!/bin/bash\n# e2e-requires: ["kvm"]\n')
            self.assertNotEqual(changed, capabilities.discover(roots, files))
            target.unlink(); files['connector'].remove(target.name)
            self.assertEqual(initial, capabilities.discover(roots, files))
            (roots['connector'] / 'test/e2e/cases' / files['connector'][0]).write_text('#!/bin/bash\n')
            with self.assertRaisesRegex(ValueError, 'missing'):
                capabilities.discover(roots, files)


class PRHostedARM(unittest.TestCase):
    def test_each_source_owner_retains_all_hosted_cases_and_exact_products(self):
        for owner in artifacts.OWNERS:
            with self.subTest(owner=owner):
                plan = fixture(historical=False)
                plan['owners'] = [owner]
                plan['lanes']['x86_64']['performance'] = (
                    ['working-set-smoke'] if owner in ('platform', 'sandboxer') else [])
                contract = copy.deepcopy(plan['case_requirements'])
                blocked = set()
                for test_owner, names in plan['case_files'].items():
                    original = names[0]
                    blocked.add(original)
                    contract['cases'][original]['requires'] = ['kvm']
                    hosted_case = original.removesuffix('.sh') + '-hosted.sh'
                    names.append(hosted_case)
                    names.sort()
                    contract['cases'][hosted_case] = {'sha256': 'c' * 64, 'requires': ['tun']}
                routing.apply(plan, contract)
                artifacts.check_plan(plan)
                self.assertEqual(plan['runner_policy'], 'pr-hosted-arm-v1')
                self.assertEqual(plan['lanes']['x86_64']['selection'],
                                 artifacts.plan_suite_selection(plan, 'x86_64', native_full=True))
                original = artifacts.plan_suite_selection(plan, 'aarch64', native_full=True)
                lane = plan['lanes']['aarch64']
                expected = sorted(set(original['cases']) - blocked)
                self.assertTrue(expected)
                self.assertEqual(lane['selection']['cases'], expected)
                self.assertEqual(lane['selection']['suites'], original['suites'])
                self.assertEqual([row for row in lane['selection']['exclusions']
                                  if row['case'] not in blocked], original['exclusions'])
                omitted = [row for row in lane['selection']['exclusions'] if row['case'] in blocked]
                self.assertEqual({row['case'] for row in omitted}, set(original['cases']) & blocked)
                for row in omitted:
                    self.assertTrue(row['reason'].startswith('PR ARM coverage requires a GitHub-hosted runner'))
                    self.assertIn('kvm', row['reason'])
                required = set().union(*(artifacts.REQUIRED[test_owner]
                    for test_owner, names in plan['case_files'].items() if set(names) & set(expected)))
                self.assertEqual(lane['selection']['required_products'], sorted(required))
                observed = [case for group in lane['groups'].values() for case in group['cases']]
                self.assertEqual(sorted(observed), expected)
                self.assertTrue(all(group['profile'] == 'hosted-arm' for group in lane['groups'].values()))
                rows = routing.matrix(plan, 'aarch64')
                self.assertEqual([row['id'] for row in rows], list(lane['groups']))
                self.assertTrue(all(row['runs_on'] == ['ubuntu-24.04-arm'] for row in rows))

    def test_exact_assets_and_saved_schema4_keep_supplemental_coverage(self):
        historical = fixture()
        self.assertNotIn('runner_policy', historical)
        artifacts.check_plan(historical)
        release = fixture(historical=False)
        release['mode'] = 'exact-assets'
        release['test_overlays'] = []
        release['lanes']['x86_64']['performance'] = []
        routing.apply(release, release['case_requirements'])
        self.assertNotIn('runner_policy', release)
        artifacts.check_plan(release)
        for plan in (historical, release):
            arm = plan['lanes']['aarch64']
            self.assertIn('basic.demo.sh', arm['selection']['cases'])
            self.assertEqual(arm['groups']['supplemental-arm--basic']['cases'], ['basic.demo.sh'])
            self.assertEqual(arm['selection'], artifacts.plan_suite_selection(plan, 'aarch64', native_full=True))
            artifacts.collect_shard_results(plan, 'aarch64', result_set(plan, 'aarch64'))

    def test_supported_public_profile_restores_case_without_owner_edits(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                plan = fixture(historical=False)
                config = copy.deepcopy(plan['runner_configuration']['value'])
                extra = copy.deepcopy(config['profiles']['hosted-arm'])
                extra['enabled'] = enabled
                extra['capabilities']['kvm']['state'] = 'supported'
                config['profiles']['hosted-arm-extra'] = extra
                with patch.object(routing, 'read_config', return_value=config):
                    routing.apply(plan, plan['case_requirements'])
                    artifacts.check_plan(plan)
                    matrix = routing.matrix(plan, 'aarch64')
                self.assertEqual('basic.demo.sh' in plan['lanes']['aarch64']['selection']['cases'], enabled)
                self.assertEqual('hosted-arm-extra--basic' in {row['id'] for row in matrix}, enabled)

    def test_unknown_and_runtime_only_requirements_are_excluded_before_execution(self):
        for case, required in (('basic.demo.sh', ['journald']), ('image.manifest.sh', ['systemd'])):
            with self.subTest(case=case):
                plan = fixture(historical=False)
                plan['case_requirements']['cases'][case]['requires'] = required
                routing.apply(plan, plan['case_requirements'])
                artifacts.check_plan(plan)
                selection = plan['lanes']['aarch64']['selection']
                self.assertNotIn(case, selection['cases'])
                row = next(row for row in selection['exclusions'] if row['case'] == case)
                self.assertTrue(row['reason'].startswith('PR ARM coverage requires a GitHub-hosted runner'))
                self.assertIn(required[0], row['reason'])
                self.assertFalse(any(case in group['cases'] for group in plan['lanes']['aarch64']['groups'].values()))

    def test_optional_network_product_is_required_only_with_its_selected_case(self):
        for required in (['tun'], ['kvm']):
            with self.subTest(required=required):
                plan = fixture(historical=False)
                plan['owners'] = ['connector']
                plan['lanes']['x86_64']['performance'] = []
                plan['case_files']['connector'].append('network.egress.sh')
                plan['case_files']['connector'].sort()
                plan['case_requirements']['cases']['network.egress.sh'] = {'sha256': 'c' * 64, 'requires': required}
                routing.apply(plan, plan['case_requirements'])
                artifacts.check_plan(plan)
                products = plan['lanes']['aarch64']['selection']['required_products']
                self.assertEqual(products, ['connector-ctl', 'connector-vpp'] if required == ['tun'] else ['connector-ctl'])

    def test_absent_public_profiles_fail_and_empty_selected_coverage_is_explicit(self):
        plan = fixture(historical=False)
        config = copy.deepcopy(plan['runner_configuration']['value'])
        config['profiles']['hosted-arm']['enabled'] = False
        with patch.object(routing, 'read_config', return_value=config):
            with self.assertRaisesRegex(ValueError, 'no enabled public'):
                routing.apply(plan, plan['case_requirements'])
        plan = fixture(historical=False)
        for requirements in plan['case_requirements']['cases'].values():
            requirements['requires'] = ['kvm']
        routing.apply(plan, plan['case_requirements'])
        artifacts.check_plan(plan)
        lane = plan['lanes']['aarch64']
        self.assertEqual(lane['selection']['cases'], [])
        self.assertEqual(lane['selection']['required_products'], [])
        self.assertEqual(lane['groups'], {})
        self.assertEqual(routing.matrix(plan, 'aarch64'), [])
        self.assertEqual({row['case'] for row in lane['selection']['exclusions']},
                         {case for names in plan['case_files'].values() for case in names})

    def test_policy_exclusions_and_selected_groups_are_bound_to_the_plan(self):
        mutations = (
            lambda p: p['lanes']['aarch64']['selection']['exclusions'].pop(),
            lambda p: p['lanes']['aarch64']['selection']['exclusions'][-1].update(reason='unavailable'),
            lambda p: p['lanes']['aarch64']['selection']['cases'].append('basic.demo.sh'),
            lambda p: p['lanes']['aarch64']['selection']['cases'].remove('network.tap.sh'),
            lambda p: p['lanes']['aarch64']['selection']['required_products'].append('connector-vpp'),
            lambda p: p['lanes']['aarch64']['groups'].pop('hosted-arm--network'),
        )
        for mutation in mutations:
            plan = fixture(historical=False)
            mutation(plan)
            with self.assertRaises(ValueError):
                artifacts.check_plan(plan)
        for marker in (None, '', 'pr-hosted-arm-v2', False):
            plan = fixture(historical=False)
            plan['runner_policy'] = marker
            with self.assertRaisesRegex(ValueError, 'runner policy'):
                routing.validate(plan)
        plan = fixture(historical=False)
        plan['mode'] = 'exact-assets'
        with self.assertRaisesRegex(ValueError, 'runner policy'):
            routing.validate(plan)

    def test_complete_hosted_evidence_is_required_and_exclusions_cannot_be_reported_as_passes(self):
        plan = fixture(historical=False)
        results = result_set(plan, 'aarch64')
        compact = artifacts.collect_shard_results(plan, 'aarch64', results)
        self.assertEqual(artifacts.expand_shards(plan, 'aarch64', compact), results)
        self.assertEqual(compact['selection'], plan['lanes']['aarch64']['selection'])
        x86 = result_set(plan, 'x86_64')
        x86['performance'] = {'arch': 'x86_64', 'plan_id': artifacts.identity(plan),
            'test_revisions': plan['test_revisions'], 'conclusion': 'success',
            'checks': ['working-set-smoke'], 'provenance_sha256': 'd' * 64,
            'timings': [{'case': 'working-set-smoke', 'exit_code': 0, 'wall_seconds': 1}]}
        records = {'aarch64': compact, 'x86_64': artifacts.collect_shard_results(plan, 'x86_64', x86)}
        self.assertEqual(artifacts.collect_results(plan, records)['architectures'], records)
        key = 'hosted-arm--network'
        mutations = (
            lambda r: r.pop(key),
            lambda r: r[key].update(conclusion='skipped'),
            lambda r: r[key].update(conclusion='cancelled'),
            lambda r: r[key].update(timings=[]),
            lambda r: r[key]['timings'][0].update(exit_code=124),
            lambda r: r[key]['execution']['runner'].update(environment='self-hosted'),
            lambda r: r[key]['cases'].append('basic.demo.sh'),
            lambda r: r.update({'supplemental-arm--basic': copy.deepcopy(r[key])}),
        )
        for mutation in mutations:
            changed = copy.deepcopy(results)
            mutation(changed)
            with self.assertRaises(ValueError):
                artifacts.collect_shard_results(plan, 'aarch64', changed)


class Allocation(unittest.TestCase):
    def test_dependency_coverage_survives_routing_and_cannot_be_dropped(self):
        for owner, path, case in (
                ('accelerator', 'pkg/tarstream/write.go', 'telemetry.usage.sh'),
                ('sandboxer', 'pkg/diffstore/single_format.go', 'orchestrator.resource-control.sh')):
            with self.subTest(owner=owner):
                plan = fixture()
                plan['owners'] = [owner]
                plan['changes'] = {owner: [path]}
                test_owner = 'sandboxer' if case.startswith('telemetry.') else 'orchestrator'
                plan['case_files'][test_owner] = sorted(plan['case_files'][test_owner] + [case])
                contract = copy.deepcopy(plan['case_requirements'])
                contract['cases'][case] = {'sha256': 'c' * 64, 'requires': ['kvm']}
                routing.apply(plan, contract)
                routing.validate(plan)
                self.assertIn(case, plan['lanes']['x86_64']['selection']['cases'])
                groups = plan['lanes']['x86_64']['groups'].values()
                self.assertEqual(sum(case in group['cases'] for group in groups), 1)
                arm = plan['lanes']['aarch64']['selection']
                self.assertNotIn(case, arm['cases'])
                self.assertTrue(any(row['case'] == case and row['reason'].startswith(
                    'PR ARM coverage requires a GitHub-hosted runner') for row in arm['exclusions']))
                forged = copy.deepcopy(plan)
                forged['lanes']['x86_64']['selection']['cases'].remove(case)
                with self.assertRaisesRegex(ValueError, 'required coverage'):
                    routing.validate(forged)

    def test_public_first_with_exact_disjoint_union(self):
        plan = fixture()
        artifacts.check_plan(plan)
        for arch, lane in plan['lanes'].items():
            cases = [case for group in lane['groups'].values() for case in group['cases']]
            self.assertEqual(len(cases), len(set(cases)))
            self.assertEqual(sorted(cases), lane['selection']['cases'])
        arm = plan['lanes']['aarch64']['groups']
        self.assertEqual(arm['supplemental-arm--basic']['cases'], ['basic.demo.sh'])
        self.assertEqual(arm['supplemental-arm--basic']['public_gaps'],
                         {'basic.demo.sh': {'hosted-arm': ['kvm']}})

    def test_public_capability_update_moves_cases_without_owner_changes(self):
        plan = fixture()
        config = plan['runner_configuration']['value']
        config['profiles']['hosted-arm']['capabilities']['kvm']['state'] = 'supported'
        groups = routing.allocate('aarch64', plan['lanes']['aarch64']['selection'], plan['case_requirements'], config)
        self.assertFalse(any(group['profile'] == 'supplemental-arm' for group in groups.values()))

    def test_unknown_cannot_satisfy_or_justify_supplemental(self):
        plan = fixture()
        config = plan['runner_configuration']['value']
        config['profiles']['hosted-arm']['capabilities']['kvm']['state'] = 'unknown'
        with self.assertRaisesRegex(ValueError, 'unresolved'):
            routing.allocate('aarch64', plan['lanes']['aarch64']['selection'], plan['case_requirements'], config)
        config['profiles']['supplemental-arm']['enabled'] = False
        with self.assertRaisesRegex(ValueError, 'no capable'):
            routing.allocate('aarch64', plan['lanes']['aarch64']['selection'], plan['case_requirements'], config)

    def test_disabled_and_unknown_supplemental_fail(self):
        for disabled in (True, False):
            plan = fixture(); config = plan['runner_configuration']['value']
            if disabled:
                config['profiles']['supplemental-arm']['enabled'] = False
            else:
                config['profiles']['supplemental-arm']['capabilities']['kvm']['state'] = 'unknown'
            with self.assertRaisesRegex(ValueError, 'no capable'):
                routing.allocate('aarch64', plan['lanes']['aarch64']['selection'], plan['case_requirements'], config)

    def test_same_priority_is_deterministic_and_empty_does_not_schedule(self):
        plan = fixture(); config = plan['runner_configuration']['value']
        config['profiles']['another-arm'] = copy.deepcopy(config['profiles']['supplemental-arm'])
        groups = routing.allocate('aarch64', plan['lanes']['aarch64']['selection'], plan['case_requirements'], config)
        self.assertIn('another-arm--basic', groups)
        self.assertEqual(routing.allocate('aarch64', {'cases': []}, plan['case_requirements'], config), {})

    def test_tampered_inventory_profile_or_group_is_rejected(self):
        for mutation in (lambda p: p['lanes']['aarch64']['groups'].pop('supplemental-arm--basic'),
                         lambda p: p['case_requirements']['cases'].pop('basic.demo.sh'),
                         lambda p: p['runner_configuration']['value']['profiles']['hosted-arm'].update(runs_on=['self-hosted']),
                         lambda p: p['lanes']['aarch64']['groups']['supplemental-arm--basic']['cases'].append('basic.fake.sh')):
            plan = fixture(); mutation(plan)
            with self.assertRaises(ValueError):
                artifacts.check_plan(plan)

    def test_partial_rerun_carries_only_the_same_plan_and_no_future_receipt(self):
        plan = fixture(); results = result_set(plan, 'aarch64')
        results['supplemental-arm--basic']['execution']['runner']['run_attempt'] = '3'
        environment = {'GITHUB_REPOSITORY': plan['execution_run']['repository'],
                       'GITHUB_RUN_ID': '1', 'GITHUB_RUN_ATTEMPT': '3'}
        with patch.dict('os.environ', environment):
            artifacts.collect_shard_results(plan, 'aarch64', results)
            results['supplemental-arm--basic']['execution']['runner']['run_attempt'] = '4'
            with self.assertRaisesRegex(ValueError, 'future'):
                artifacts.collect_shard_results(plan, 'aarch64', results)

    def test_compact_dual_architecture_evidence_remains_lossless(self):
        plan = fixture()
        records = {}
        for arch in artifacts.ARCHES:
            shards = result_set(plan, arch)
            complete = dict(shards)
            if plan['lanes'][arch]['performance']:
                complete['performance'] = {'arch': arch, 'plan_id': artifacts.identity(plan),
                    'test_revisions': plan['test_revisions'], 'conclusion': 'success',
                    'checks': ['working-set-smoke'], 'provenance_sha256': 'd' * 64,
                    'timings': [{'case': 'working-set-smoke', 'exit_code': 0, 'wall_seconds': 1}]}
            records[arch] = artifacts.collect_shard_results(plan, arch, complete)
            self.assertEqual(artifacts.expand_shards(plan, arch, records[arch]), shards)
        accepted = artifacts.collect_results(plan, records)
        self.assertEqual(accepted['architectures'], records)
        changed = copy.deepcopy(records)
        changed['aarch64']['shards']['supplemental-arm--basic']['timings'][0]['exit_code'] = False
        with self.assertRaises(ValueError):
            artifacts.collect_results(plan, changed)

    def test_final_gate_requires_every_group_and_identity(self):
        plan = fixture(); results = result_set(plan, 'aarch64')
        compact = artifacts.collect_shard_results(plan, 'aarch64', results)
        self.assertEqual(artifacts.expand_shards(plan, 'aarch64', compact), results)
        changed = copy.deepcopy(compact)
        changed['shards']['supplemental-arm--basic']['plan_id'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'overrides'):
            artifacts.expand_shards(plan, 'aarch64', changed)
        key = 'supplemental-arm--basic'
        mutations = [lambda r: r.pop(key), lambda r: r[key].update(conclusion='cancelled'),
                     lambda r: r[key].update(conclusion='failure'), lambda r: r[key].update(capabilities={}),
                     lambda r: r[key]['execution'].update(image_id='invalid'),
                     lambda r: r[key]['execution']['runner'].update(run_attempt='1'),
                     lambda r: r[key].update(provenance_sha256='0' * 64),
                     lambda r: r[key].update(cases=[])]
        for mutation in mutations:
            changed = copy.deepcopy(results); mutation(changed)
            with self.assertRaises(ValueError):
                artifacts.collect_shard_results(plan, 'aarch64', changed)


# Independent selected case inventory from both recorded plans; this is not
# generated from the implementation's optional cost hints.
ORCHESTRATOR_CASES = (
    'orchestrator.api.sh',
    'orchestrator.checkpoint-holders.sh',
    'orchestrator.checkpoint.sh',
    'orchestrator.cluster-faults.sh',
    'orchestrator.cluster-legacy-runtime.sh',
    'orchestrator.cluster-lifecycle-postgres.sh',
    'orchestrator.cluster-lifecycle-sqlite.sh',
    'orchestrator.cluster-lifecycle.sh',
    'orchestrator.cluster-migration.sh',
    'orchestrator.cluster-recovery.sh',
    'orchestrator.cluster-reset.sh',
    'orchestrator.exec.sh',
    'orchestrator.idle-condition.sh',
    'orchestrator.idle-timeout.sh',
    'orchestrator.launch-recovery.sh',
    'orchestrator.lifecycle.sh',
    'orchestrator.mmds-recovery.sh',
    'orchestrator.mmds.sh',
    'orchestrator.pause-wake.sh',
    'orchestrator.proxy-auth.sh',
    'orchestrator.proxy-inplace-restart.sh',
    'orchestrator.proxy-restart.sh',
    'orchestrator.proxy-wake.sh',
    'orchestrator.proxy.sh',
    'orchestrator.reset.sh',
    'orchestrator.resource-admission.sh',
    'orchestrator.resource-control.sh',
    'orchestrator.resource-recovery.sh',
    'orchestrator.resource-reservation.sh',
    'orchestrator.resource-startup.sh',
    'orchestrator.runtask.sh',
    'orchestrator.snapshot.sh',
    'orchestrator.static-startup.sh',
    'orchestrator.systemd.sh',
    'orchestrator.workspace.sh',
)


def partition_fixture(*, historical=True):
    plan = fixture()
    plan['case_files']['orchestrator'] = list(ORCHESTRATOR_CASES)
    contract = copy.deepcopy(plan['case_requirements'])
    for name in ORCHESTRATOR_CASES:
        contract['cases'][name] = {
            'sha256': 'e' * 64,
            'requires': [] if name in (
                'orchestrator.api.sh', 'orchestrator.proxy.sh', 'orchestrator.runtask.sh') else ['kvm'],
        }
    routing.apply(plan, contract)
    if historical:
        plan.pop('runner_policy', None)
        plan['grouping_policy'] = routing.GROUPING_POLICY
        for arch, lane in plan['lanes'].items():
            lane['selection'] = artifacts.plan_suite_selection(plan, arch, native_full=True)
            lane['groups'] = routing.allocate(arch, lane['selection'], contract,
                                              plan['runner_configuration']['value'], routing.GROUPING_POLICY)
    return plan


class CompleteCasePartitions(unittest.TestCase):
    def test_new_plans_keep_one_group_per_validation_topic(self):
        plan = partition_fixture(historical=False)
        self.assertNotIn('grouping_policy', plan)
        artifacts.check_plan(plan)
        for arch, lane in plan['lanes'].items():
            topics = [(group['profile'], group['suite']) for group in lane['groups'].values()]
            self.assertEqual(len(topics), len(set(topics)))
            self.assertTrue(all(name == group['profile'] + '--' + group['suite']
                                for name, group in lane['groups'].items()))
            selected = [case for group in lane['groups'].values() for case in group['cases']]
            self.assertEqual(len(selected), len(set(selected)))
            self.assertEqual(set(selected), set(lane['selection']['cases']))

    def test_complete_cases_keep_their_capable_profile_and_exact_once_coverage(self):
        plan = partition_fixture()
        artifacts.check_plan(plan)
        for arch, lane in plan['lanes'].items():
            legacy = routing.allocate(arch, lane['selection'], plan['case_requirements'],
                                      plan['runner_configuration']['value'])
            expected = {case: group['profile'] for group in legacy.values() for case in group['cases']}
            observed = [(case, group['profile']) for group in lane['groups'].values() for case in group['cases']]
            self.assertEqual(len(observed), len(expected))
            self.assertEqual(dict(observed), expected)
            orch = [group for group in lane['groups'].values() if group['suite'] == 'orchestrator']
            self.assertEqual(len(orch), 4 if arch == 'x86_64' else 5)
            for group in orch:
                self.assertEqual(group['cases'], sorted(group['cases']))
                self.assertEqual(group['requires'], sorted({
                    cap for case in group['cases'] for cap in plan['case_requirements']['cases'][case]['requires']}))
                for case, gaps in group['public_gaps'].items():
                    self.assertEqual(gaps, next(old['public_gaps'][case] for old in legacy.values()
                                                if case in old['public_gaps']))

    def test_small_hosted_group_is_not_multiplied(self):
        plan = partition_fixture()
        groups = plan['lanes']['aarch64']['groups']
        self.assertEqual(groups['hosted-arm--orchestrator']['cases'], [
            'orchestrator.api.sh', 'orchestrator.proxy.sh', 'orchestrator.runtask.sh'])
        self.assertEqual(sum(g['profile'] == 'supplemental-arm' and g['suite'] == 'orchestrator'
                             for g in groups.values()), 4)

    def test_unknown_case_is_selected_once_without_a_timing_hint(self):
        plan = partition_fixture()
        name = 'orchestrator.future-case.sh'
        self.assertNotIn(name, routing.ORCHESTRATOR_COST)
        plan['case_files']['orchestrator'].append(name)
        plan['case_files']['orchestrator'].sort()
        contract = copy.deepcopy(plan['case_requirements'])
        contract['cases'][name] = {'sha256': 'f' * 64, 'requires': ['tun']}
        routing.apply(plan, contract)
        artifacts.check_plan(plan)
        for lane in plan['lanes'].values():
            self.assertEqual(sum(name in group['cases'] for group in lane['groups'].values()), 1)

    def test_future_case_cannot_bypass_missing_capability(self):
        plan = partition_fixture()
        config = copy.deepcopy(plan['runner_configuration']['value'])
        config['profiles']['hosted-arm']['capabilities']['kvm']['state'] = 'unknown'
        with self.assertRaisesRegex(ValueError, 'unresolved'):
            routing.allocate('aarch64', plan['lanes']['aarch64']['selection'],
                             plan['case_requirements'], config, routing.GROUPING_POLICY)

    def test_grouping_is_deterministic_for_selected_input_order(self):
        plan = partition_fixture()
        selected = {'cases': list(ORCHESTRATOR_CASES)}
        config = plan['runner_configuration']['value']
        expected = routing.allocate('x86_64', selected, plan['case_requirements'], config, routing.GROUPING_POLICY)
        selected['cases'].reverse()
        self.assertEqual(routing.allocate('x86_64', selected, plan['case_requirements'],
                                          config, routing.GROUPING_POLICY), expected)

    def test_legacy_schema4_interpretation_and_collection_remain_valid(self):
        plan = partition_fixture()
        plan.pop('grouping_policy')
        for arch, lane in plan['lanes'].items():
            lane['groups'] = routing.allocate(arch, lane['selection'], plan['case_requirements'],
                                             plan['runner_configuration']['value'])
        artifacts.check_plan(plan)
        self.assertIn('hosted-x86--orchestrator', plan['lanes']['x86_64']['groups'])
        results = result_set(plan, 'aarch64')
        self.assertEqual(artifacts.expand_shards(
            plan, 'aarch64', artifacts.collect_shard_results(plan, 'aarch64', results)), results)

    def test_policy_cannot_be_stripped_or_changed_on_partitioned_plan(self):
        for mutate in (lambda p: p.pop('grouping_policy'),
                       lambda p: p.update(grouping_policy=None),
                       lambda p: p.update(grouping_policy=True),
                       lambda p: p.update(grouping_policy='unknown-v2')):
            plan = partition_fixture()
            mutate(plan)
            with self.assertRaises(ValueError):
                artifacts.check_plan(plan)

    def test_collector_requires_every_partition_and_its_exact_cases(self):
        plan = partition_fixture()
        complete = result_set(plan, 'aarch64')
        artifacts.collect_shard_results(plan, 'aarch64', complete)
        parts = [name for name, group in plan['lanes']['aarch64']['groups'].items()
                 if group['suite'] == 'orchestrator' and group['profile'] == 'supplemental-arm']
        self.assertEqual(len(parts), 4)
        for mutate in (lambda r: r.pop(parts[0]),
                       lambda r: r[parts[0]].update(cases=[]),
                       lambda r: r[parts[1]]['cases'].append(r[parts[0]]['cases'][0]),
                       lambda r: r[parts[0]].update(conclusion='cancelled'),
                       lambda r: r[parts[0]]['execution'].update(profile='hosted-arm')):
            changed = copy.deepcopy(complete)
            mutate(changed)
            with self.assertRaises(ValueError):
                artifacts.collect_shard_results(plan, 'aarch64', changed)

    def test_matrix_keeps_existing_resources_executor_and_runtime(self):
        plan = partition_fixture()
        for arch in artifacts.ARCHES:
            matrix = routing.matrix(plan, arch)
            self.assertEqual({item['id'] for item in matrix}, set(plan['lanes'][arch]['groups']))
            for item in matrix:
                group = plan['lanes'][arch]['groups'][item['id']]
                profile = plan['runner_configuration']['value']['profiles'][group['profile']]
                self.assertEqual(item['runs_on'], profile['runs_on'])
                self.assertEqual(item['executor'], profile['executor'])
                self.assertEqual(item['timeout_minutes'], profile['resources']['timeout_minutes'])
                self.assertEqual(item['runtime'], group['runtime'])

    def test_forged_group_assignment_is_rejected_even_with_same_total_cases(self):
        plan = partition_fixture()
        groups = plan['lanes']['x86_64']['groups']
        parts = [name for name, group in groups.items() if group['suite'] == 'orchestrator']
        groups[parts[0]]['cases'][0], groups[parts[1]]['cases'][0] = (
            groups[parts[1]]['cases'][0], groups[parts[0]]['cases'][0])
        with self.assertRaisesRegex(ValueError, 'execution groups'):
            artifacts.check_plan(plan)



class RuntimeTransport(unittest.TestCase):
    def test_only_clean_runtime_groups_download_the_separate_archive(self):
        jobs = yaml.safe_load((artifacts.ROOT / '.github/workflows/integration-architecture.yml').read_text())['jobs']
        uploads = {step['with']['name']: step for step in jobs['prepare']['steps']
                   if 'actions/upload-artifact@' in step.get('uses', '')}
        prepared = uploads['integration-prepared-${{ inputs.arch }}-${{ github.run_id }}']
        runtime = uploads['integration-runtime-${{ inputs.arch }}-${{ github.run_id }}']
        self.assertEqual(prepared['with']['path'], 'prepared.tar.gz')
        self.assertEqual(runtime['with']['path'], 'runtime.tar.gz')
        self.assertEqual(runtime['if'], "needs.build.outputs.product_cases == 'true'")
        for upload in (prepared, runtime):
            self.assertEqual(upload['with']['if-no-files-found'], 'error')
            self.assertEqual(upload['with']['compression-level'], 0)
        downloads = [step for step in jobs['e2e']['steps']
                     if step.get('with', {}).get('name', '').startswith('integration-runtime-')]
        self.assertEqual(len(downloads), 1)
        self.assertEqual(downloads[0]['if'], "matrix.group.runtime == 'runtime-only'")
        self.assertEqual(downloads[0]['with']['name'], runtime['with']['name'])
        self.assertEqual(downloads[0]['with']['path'], '${{ env.E2E_WORKSPACE }}/runtime-transport')
        prepared_download = next(step for step in jobs['e2e']['steps']
                                 if step.get('with', {}).get('name', '').startswith('integration-prepared-'))
        self.assertNotEqual(downloads[0]['with']['path'], prepared_download['with']['path'])
        self.assertFalse(any(step.get('with', {}).get('name', '').startswith('integration-runtime-')
                             for step in jobs['performance']['steps']))
        release = yaml.safe_load((artifacts.ROOT / '.github/workflows/aggregate-release.yml').read_text())
        cleanup = next(step['run'] for step in release['jobs']['cleanup']['steps']
                       if step.get('name') == 'Delete release workflow artifacts')
        query = cleanup.split("--jq '", 1)[1].split("'", 1)[0]
        rows = [{'id': index, 'name': name} for index, name in enumerate((
            'integration-prepared-x86_64-123', 'integration-runtime-x86_64-123',
            'integration-runtime-aarch64-123', 'integration-workbench-result-x86_64-A-123-1',
            'integration-shard-x86_64-snapshot-123', 'unrelated-artifact'))]
        deleted = subprocess.check_output(['jq', '-r', query], input=json.dumps({'artifacts': rows}), text=True)
        self.assertEqual(deleted.splitlines(), ['0', '1', '2'])
        plan = fixture()
        legacy = copy.deepcopy(plan)
        legacy['schema'] = 3
        legacy.pop('case_requirements')
        legacy.pop('runner_configuration')
        for arch, lane in legacy['lanes'].items():
            lane.pop('groups')
            lane['selection'] = artifacts.plan_suite_selection(legacy, arch)
        for candidate in (plan, legacy):
            for arch in artifacts.ARCHES:
                for group in routing.matrix(candidate, arch):
                    suite = group['id'].split('--')[-1]
                    self.assertEqual(group['runtime'] == 'runtime-only',
                                     artifacts.requires_clean_runtime(arch, suite))

    def test_historical_native_execution_needs_only_its_selected_runtime(self):
        spec = importlib.util.spec_from_file_location('runtime_selection', Path(__file__).with_name('run-capability-group.py'))
        driver = importlib.util.module_from_spec(spec); spec.loader.exec_module(driver)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = fixture()
            config = plan['runner_configuration']['value']
            config['profiles']['hosted-x86']['executor'] = 'native'
            plan['runner_configuration']['sha256'] = artifacts.identity(config)
            args = argparse.Namespace(plan=root / 'plan.json', workspace=root / 'prepared', arch='x86_64',
                group='hosted-x86--basic', runtime=root / 'absent-runtime.tar.gz', result=root / 'result.json')
            args.plan.write_text(json.dumps(plan))
            provenance = {'arch': 'x86_64', 'preparation_environment': {
                'kind': 'clean-container', 'verified': True, 'image_id': 'sha256:' + 'f' * 64,
                'archive_sha256': '0' * 64, 'compilers': [], 'component_source_trees': []}}
            execution = Mock()
            with patch.object(driver.artifacts, 'verify_workspace', return_value=provenance), \
                 patch.object(driver.platform, 'machine', return_value='x86_64'), \
                 patch.object(driver.routing, 'runner_identity', return_value={}), \
                 patch.object(driver, 'run_module', return_value=execution), \
                 patch.object(driver.routing, 'read_config', return_value=config), \
                 patch.object(driver.runtime_archive.subprocess, 'run') as docker:
                driver.execute(args)
                self.assertIsNone(execution.execute.call_args.args[5])
                execution.reset_mock()
                args.group = 'hosted-x86--storage'
                with self.assertRaisesRegex(ValueError, 'archive identity'):
                    driver.execute(args)
                execution.execute.assert_not_called()
                docker.assert_not_called()

    def test_changed_runtime_is_rejected_before_docker(self):
        import runtime_archive
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'runtime.tar.gz'
            archive.write_bytes(b'changed archive')
            provenance = {'arch': 'aarch64', 'preparation_environment': {
                'kind': 'clean-container', 'verified': True, 'image_id': 'sha256:' + 'f' * 64,
                'archive_sha256': '0' * 64, 'compilers': [], 'component_source_trees': []}}
            with patch.object(runtime_archive.subprocess, 'run') as docker:
                with self.assertRaisesRegex(ValueError, 'archive identity'):
                    runtime_archive.load(archive, provenance)
                docker.assert_not_called()

    def test_host_collection_rejects_output_links_and_special_files(self):
        import importlib.util
        import os
        spec = importlib.util.spec_from_file_location('group_driver', Path(__file__).with_name('run-capability-group.py'))
        driver = importlib.util.module_from_spec(spec); spec.loader.exec_module(driver)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / 'private'; target.write_text('never collect')
            link = root / 'result.json'; link.symlink_to(target)
            with self.assertRaises(OSError):
                driver.read_owned(link)
            link.unlink(); os.mkfifo(link)
            with self.assertRaisesRegex(ValueError, 'unsafe'):
                driver.read_owned(link)
            link.unlink(); link.write_bytes(b'x' * 11)
            with self.assertRaisesRegex(ValueError, 'excessive'):
                driver.read_owned(link, limit=10)

    def test_workbench_names_are_stable_and_unique_per_task_directory(self):
        spec = importlib.util.spec_from_file_location('group_names', Path(__file__).with_name('run-capability-group.py'))
        driver = importlib.util.module_from_spec(spec); spec.loader.exec_module(driver)
        with tempfile.TemporaryDirectory() as directory:
            first, second = Path(directory) / 'runner-one/group', Path(directory) / 'runner-two/group'
            self.assertNotEqual(driver.instance(first).name, driver.instance(second).name)
            self.assertEqual(driver.instance(first), driver.instance(first))
            for operation in ('start', 'exec', 'cleanup'):
                command = driver.command(first, operation)
                self.assertEqual(command[command.index('--name') + 1], driver.instance(first).name)

    def test_start_case_and_cancellation_failures_cleanup_without_success(self):
        spec = importlib.util.spec_from_file_location('group_lifecycle', Path(__file__).with_name('run-capability-group.py'))
        driver = importlib.util.module_from_spec(spec); spec.loader.exec_module(driver)
        for phase, error, conclusion in (
                ('start', subprocess.CalledProcessError(1, ['start']), 'failure'),
                ('exec', subprocess.CalledProcessError(23, ['exec']), 'failure'),
                ('exec', InterruptedError('cancelled'), 'cancelled')):
            with self.subTest(phase=phase, error=error), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); plan = fixture()
                args = argparse.Namespace(plan=root / 'plan.json', workspace=root / 'prepared', arch='aarch64',
                    group='supplemental-arm--basic', runtime=root / 'runtime.tar.gz', result=root / 'result.json',
                    readers=root / 'readers', inputs=root / 'inputs', root=root / 'state')
                args.plan.write_text(json.dumps(plan))
                def invoke(command, **options):
                    if phase in command:
                        raise error
                    return subprocess.CompletedProcess(command, 0)
                with patch.object(driver.artifacts, 'verify_workspace', return_value={}), \
                     patch.object(driver.platform, 'machine', return_value='aarch64'), \
                     patch.object(driver.routing, 'runner_identity', return_value={}), \
                     patch.object(driver.shutil, 'copytree'), patch.object(driver.shutil, 'copy2'), \
                     patch.object(driver.image_pull, 'pull_image'), \
                     patch.object(driver.subprocess, 'check_output', return_value=json.dumps([dict(Os='linux', Architecture='arm64', Id='sha256:' + 'e'*64, Config={'Labels': {'org.opencontainers.image.version': 'release-v1.2.3', 'org.opencontainers.image.source': 'https://github.com/kuasar-sandbox/kuasar-sandbox'}})])), \
                     patch.object(driver.subprocess, 'run', side_effect=invoke), patch.object(driver, 'cleanup') as clean, \
                     patch.object(driver, 'capture_startup_daemons', side_effect=OSError('private diagnostic error')) as diagnostic:
                    with self.assertRaises(type(error)):
                        driver.execute(args)
                    clean.assert_called_once_with(args.root)
                result = json.loads(args.result.read_text())
                self.assertEqual(result['conclusion'], conclusion)
                self.assertEqual(result['plan_id'], artifacts.identity(plan))
                if conclusion == 'cancelled':
                    diagnostic.assert_not_called()
                else:
                    diagnostic.assert_called_once_with(args.root)
                    self.assertEqual(result['startup_diagnostic_error'], 'OSError')
                    self.assertNotIn('private diagnostic error', json.dumps(result))


class StartupDiagnostics(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('group_diagnostics', Path(__file__).with_name('run-capability-group.py'))
        self.driver = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.driver)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.driver.instance(self.root)
        self.state.mkdir()
        (self.state / 'instance.json').write_text('{}')
        self.launcher = Mock()
        self.launcher.record.return_value = {'status': 'failed-start', 'mode': 'system'}
        self.launcher.owned_container.return_value = {'Id': 'owned-id', 'State': {'Running': True}}

    def test_failed_start_queries_only_owned_private_daemons_and_redacts_output(self):
        def run(command, **kwargs):
            self.assertEqual(command[:3], ['docker', 'exec', 'owned-id'])
            self.assertEqual(kwargs['timeout'], 5)
            self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
            if command[3] == 'systemctl':
                self.assertEqual(command[4:7], ['show', 'docker.service', 'containerd.service'])
                self.assertNotIn('--property=Environment', command)
                text = 'Id=docker.service\nMainPID=23\nActiveState=active\nEnvironment=private-secret\n'
            else:
                self.assertEqual(command[3], 'journalctl')
                self.assertIn('--unit=docker.service', command)
                self.assertIn('--unit=containerd.service', command)
                self.assertIn('--lines=200', command)
                self.assertNotIn('--all', command)
                text = json.dumps({'MESSAGE': 'failed to dial private-secret context deadline exceeded',
                    '_SYSTEMD_UNIT': 'docker.service', '_PID': '23', '__REALTIME_TIMESTAMP': '12345'}) + '\n'
            kwargs['stdout'].write(text.encode())
            return subprocess.CompletedProcess(command, 0)
        with patch.object(self.driver, 'workbench_launcher', return_value=self.launcher), \
                patch.object(self.driver.subprocess, 'run', side_effect=run) as calls:
            self.driver.capture_startup_daemons(self.root)
        self.assertEqual(calls.call_count, 2)
        self.launcher.record.assert_called_once_with(self.state)
        self.launcher.owned_container.assert_called_once_with(self.launcher.record.return_value)
        path, = (self.state / 'output').glob('startup-daemons-*.log')
        evidence = json.loads(path.read_text())
        self.assertEqual(evidence['units']['rows'], [{'Id': 'docker.service'}, {'MainPID': '23'}, {'ActiveState': 'active'}])
        self.assertEqual(evidence['journal']['rows'][0]['terms'], ['context deadline exceeded', 'failed to dial'])
        self.assertEqual(evidence['journal']['rows'][0]['unit'], 'docker.service')
        self.assertNotIn('private-secret', path.read_text())
        destination = self.root / 'retained'
        self.driver.diagnostics(self.root, destination)
        self.assertEqual((destination / path.name).read_bytes(), path.read_bytes())

    def test_timeout_is_recorded_without_retry_or_secret_error_contents(self):
        with patch.object(self.driver.subprocess, 'run', side_effect=subprocess.TimeoutExpired('private-secret', 5)) as run:
            evidence = self.driver.startup_daemons('owned-id')
        self.assertEqual(run.call_count, 2)
        self.assertEqual(evidence['units'], {'error': 'TimeoutExpired'})
        self.assertEqual(evidence['journal'], {'error': 'TimeoutExpired'})
        self.assertNotIn('private-secret', json.dumps(evidence))

    def test_success_build_stopped_and_foreign_containers_cannot_be_queried(self):
        for data in ({'mode': 'system', 'status': 'running'}, {'mode': 'build', 'status': 'failed-start'}):
            self.launcher.record.return_value = data
            with patch.object(self.driver, 'workbench_launcher', return_value=self.launcher), \
                    patch.object(self.driver, 'startup_daemons') as query:
                self.driver.capture_startup_daemons(self.root)
            query.assert_not_called()
        self.launcher.record.return_value = {'status': 'failed-start', 'mode': 'system'}
        self.launcher.owned_container.return_value = {'Id': 'owned-id', 'State': {'Running': False}}
        with patch.object(self.driver, 'workbench_launcher', return_value=self.launcher), \
                patch.object(self.driver, 'startup_daemons') as query:
            self.driver.capture_startup_daemons(self.root)
        query.assert_not_called()
        self.launcher.owned_container.side_effect = ValueError('foreign container')
        with patch.object(self.driver, 'workbench_launcher', return_value=self.launcher), \
                patch.object(self.driver, 'startup_daemons') as query:
            with self.assertRaisesRegex(ValueError, 'foreign'):
                self.driver.capture_startup_daemons(self.root)
        query.assert_not_called()

    def test_diagnostic_output_cannot_escape_instance(self):
        outside = self.root / 'unrelated'; outside.mkdir()
        (self.state / 'output').symlink_to(outside, target_is_directory=True)
        with patch.object(self.driver, 'workbench_launcher', return_value=self.launcher), \
                patch.object(self.driver, 'startup_daemons', return_value={}):
            with self.assertRaisesRegex(ValueError, 'escaping'):
                self.driver.capture_startup_daemons(self.root)
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
