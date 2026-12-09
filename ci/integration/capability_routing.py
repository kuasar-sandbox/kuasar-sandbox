"""Trusted runner profiles and deterministic capability allocation.

No owner metadata can supply a runner label, image, command or priority.
Historical plans retain their original interpretation in artifacts.py.
"""
import json
import os
import re
from pathlib import Path

import artifacts
import execution_images

CONFIG = Path(__file__).with_name('runner-capabilities.json')
STATES = {'supported', 'unsupported', 'unknown'}

# The framework owns this policy; owner files cannot alter placement or coverage.
# Keep an absent marker as the original schema-4 interpretation. New policy
# revisions must retain existing interpretations for saved plans and receipts.
GROUPING_POLICY = 'orchestrator-four-v1'
PR_RUNNER_POLICY = 'pr-hosted-arm-v1'
# Conservative scheduling hints from two recorded complete runs, rounded to 5s.
# They never select tests or change their timeouts. Future cases remain included.
ORCHESTRATOR_COST = {
    'orchestrator.api.sh': 5,
    'orchestrator.checkpoint-holders.sh': 330,
    'orchestrator.checkpoint.sh': 50,
    'orchestrator.cluster-faults.sh': 45,
    'orchestrator.cluster-legacy-runtime.sh': 25,
    'orchestrator.cluster-lifecycle-postgres.sh': 45,
    'orchestrator.cluster-lifecycle-sqlite.sh': 25,
    'orchestrator.cluster-lifecycle.sh': 30,
    'orchestrator.cluster-migration.sh': 25,
    'orchestrator.cluster-recovery.sh': 20,
    'orchestrator.cluster-reset.sh': 25,
    'orchestrator.exec.sh': 40,
    'orchestrator.idle-condition.sh': 15,
    'orchestrator.idle-timeout.sh': 145,
    'orchestrator.launch-recovery.sh': 215,
    'orchestrator.lifecycle.sh': 85,
    'orchestrator.mmds-recovery.sh': 20,
    'orchestrator.mmds.sh': 25,
    'orchestrator.pause-wake.sh': 45,
    'orchestrator.proxy-auth.sh': 20,
    'orchestrator.proxy-inplace-restart.sh': 135,
    'orchestrator.proxy-restart.sh': 20,
    'orchestrator.proxy-wake.sh': 130,
    'orchestrator.proxy.sh': 35,
    'orchestrator.reset.sh': 65,
    'orchestrator.resource-admission.sh': 15,
    'orchestrator.resource-control.sh': 30,
    'orchestrator.resource-recovery.sh': 65,
    'orchestrator.resource-reservation.sh': 30,
    'orchestrator.resource-startup.sh': 220,
    'orchestrator.runtask.sh': 5,
    'orchestrator.snapshot.sh': 105,
    'orchestrator.static-startup.sh': 40,
    'orchestrator.systemd.sh': 45,
    'orchestrator.workspace.sh': 190,
}


def partition_groups(groups, requirements, policy):
    artifacts.require(policy is None or policy == GROUPING_POLICY, 'unsupported grouping policy')
    if policy is None:
        return dict(sorted(groups.items()))
    result = {}
    for key, group in groups.items():
        if group['suite'] != 'orchestrator' or len(group['cases']) <= 8:
            result[key] = group
            continue
        buckets, loads = [[] for _ in range(4)], [0] * 4
        for case in sorted(group['cases'], key=lambda case: (-ORCHESTRATOR_COST.get(case, 60), case)):
            index = min(range(4), key=lambda index: (loads[index], index))
            buckets[index].append(case)
            loads[index] += ORCHESTRATOR_COST.get(case, 60)
        for index, cases in enumerate(buckets, 1):
            if not cases:
                continue
            name = group['profile'] + '--' + str(index) + '--' + group['suite']
            result[name] = dict(group, cases=sorted(cases),
                requires=sorted({cap for case in cases for cap in requirements['cases'][case]['requires']}),
                public_gaps={case: group['public_gaps'][case] for case in sorted(cases)
                             if case in group['public_gaps']})
    return dict(sorted(result.items()))


def validate_config(config):
    require = artifacts.require
    capabilities = artifacts.capabilities_module().CAPABILITIES
    require(isinstance(config, dict) and set(config) == {'schema', 'profiles'} and type(config['schema']) is int and config['schema'] == 1,
            'unsupported runner capability configuration')
    profiles = config['profiles']
    require(isinstance(profiles, dict) and profiles, 'empty runner profile configuration')
    for name, profile in profiles.items():
        require(re.fullmatch(r'[a-z][a-z0-9-]{0,47}', name), 'invalid runner profile ID')
        require(set(profile) == {'arch', 'public', 'enabled', 'priority', 'runs_on', 'executor',
                                 'capabilities', 'resources'}, 'invalid runner profile fields: ' + name)
        require(profile['arch'] in artifacts.ARCHES and type(profile['public']) is bool and
                type(profile['enabled']) is bool and type(profile['priority']) is int and
                profile['priority'] >= 0, 'invalid runner selection policy: ' + name)
        require(profile['executor'] in {'native', 'workbench-system'}, 'unknown E2E executor')
        labels = profile['runs_on']
        require(isinstance(labels, list) and labels and len(set(labels)) == len(labels) and
                all(isinstance(label, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', label)
                    for label in labels), 'invalid runner labels')
        if profile['public']:
            require(labels == [{'x86_64': 'ubuntu-24.04', 'aarch64': 'ubuntu-24.04-arm'}[profile['arch']]]
                    and profile['executor'] in ({'native', 'workbench-system'} if profile['arch'] == 'x86_64' else {'native'}),
                    'public E2E profile differs from hosted execution')
        else:
            require(profile['executor'] == 'workbench-system' and 'self-hosted' in labels and
                    {'Linux', {'x86_64': 'X64', 'aarch64': 'ARM64'}[profile['arch']]} <= set(labels),
                    'supplemental E2E requires a native Linux Workbench runner')
        resource = profile['resources']
        require(set(resource) == {'cpus', 'memory_gib', 'timeout_minutes'} and
                all(type(value) is int and value > 0 for value in resource.values()) and
                resource['timeout_minutes'] <= 360, 'invalid E2E resource budget')
        require(set(profile['capabilities']) == capabilities, 'runner profile must classify every capability')
        for capability, fact in profile['capabilities'].items():
            require(isinstance(fact, dict) and set(fact) == {'state', 'evidence'} and
                    fact['state'] in STATES and isinstance(fact['evidence'], str) and fact['evidence'].strip(),
                    'invalid capability evidence: ' + name + '/' + capability)
    return config


def read_config():
    return validate_config(artifacts.capabilities_module().loads(CONFIG.read_text()))


def effective(profile, capability, runtime):
    # The existing runtime-only container has no service manager. A host's
    # capabilities cannot erase the selected executor's limitations.
    if runtime == 'runtime-only' and capability in {'systemd', 'journald', 'podman', 'quadlet'}:
        return 'unsupported'
    return profile['capabilities'][capability]['state']


def allocate(arch, selection, requirements, config, policy=None):
    validate_config(config)
    profiles = {name: profile for name, profile in config['profiles'].items()
                if profile['arch'] == arch and profile['enabled']}
    public = {name: profile for name, profile in profiles.items() if profile['public']}
    artifacts.require(public, 'no enabled public capability profile for ' + arch)
    groups = {}
    for case in selection['cases']:
        suite = case.split('.')[0]
        runtime = 'runtime-only' if artifacts.requires_clean_runtime(arch, suite) else 'system'
        required = requirements['cases'][case]['requires']
        matches = [name for name, profile in profiles.items()
                   if all(effective(profile, cap, runtime) == 'supported' for cap in required)]
        matches.sort(key=lambda name: (not profiles[name]['public'], profiles[name]['priority'], name))
        diagnostics = {name: {cap: effective(profile, cap, runtime) for cap in required
                             if effective(profile, cap, runtime) != 'supported'}
                       for name, profile in profiles.items()}
        artifacts.require(matches, f'no capable {arch} runner for {case}: {diagnostics}')
        name = matches[0]
        missing = {key: sorted(cap for cap in required if effective(profile, cap, runtime) == 'unsupported')
                   for key, profile in public.items()}
        if not profiles[name]['public']:
            artifacts.require(all(missing.values()),
                              f'public capability is unresolved for {arch}/{case}: {diagnostics}')
        key = name + '--' + suite
        group = groups.setdefault(key, {'profile': name, 'suite': suite, 'runtime': runtime,
                                       'cases': [], 'requires': [], 'public_gaps': {}})
        group['cases'].append(case)
        group['requires'] = sorted(set(group['requires']) | set(required))
        if not profiles[name]['public']:
            group['public_gaps'][case] = missing
    return partition_groups(groups, requirements, policy)


def select_cases(plan, arch, contract, config):
    selection = artifacts.plan_suite_selection(plan, arch, native_full=True)
    if arch != 'aarch64' or plan.get('runner_policy') != PR_RUNNER_POLICY:
        return selection
    profiles = [profile for profile in config['profiles'].values()
                if profile['arch'] == arch and profile['enabled'] and profile['public']]
    artifacts.require(profiles, 'no enabled public capability profile for ' + arch)
    cases = []
    for case in selection['cases']:
        runtime = 'runtime-only' if artifacts.requires_clean_runtime(arch, case.split('.')[0]) else 'system'
        required = contract['cases'][case]['requires']
        if any(all(effective(profile, cap, runtime) == 'supported' for cap in required)
               for profile in profiles):
            cases.append(case)
        else:
            selection['exclusions'].append({
                'case': case,
                'reason': 'PR ARM coverage requires a GitHub-hosted runner supporting ' + ', '.join(required),
            })
    owners = {case: owner for owner, names in plan['case_files'].items() for case in names}
    products = set().union(*(artifacts.REQUIRED[owners[case]] for case in cases))
    if 'network.egress.sh' in cases:
        products.add('connector-vpp')
    selection.update(cases=cases, required_products=sorted(products))
    return selection


def apply(plan, contract):
    if contract is None:
        # The caller may only produce a historical-format plan for wholly
        # historical inputs. New inputs cannot opt out of the contract.
        return plan
    config = read_config()
    # New tasks retain a meaningful profile/suite topic. Cost-only numbered
    # partitions duplicate preparation and have no separate validation purpose.
    # Keep the old reader below only for already recorded plans and receipts.
    plan.pop('grouping_policy', None)
    plan.update(schema=4, case_requirements=contract,
                runner_configuration={'sha256': artifacts.identity(config), 'value': config})
    if plan['mode'] == 'source':
        plan['runner_policy'] = PR_RUNNER_POLICY
    else:
        plan.pop('runner_policy', None)
    for arch, lane in plan['lanes'].items():
        lane['selection'] = select_cases(plan, arch, contract, config)
        lane['groups'] = allocate(arch, lane['selection'], contract, config)
    return plan


def validate(plan):
    contract = artifacts.capabilities_module().validate(plan['case_requirements'], plan['case_files'])
    frozen = plan['runner_configuration']
    artifacts.require(set(frozen) == {'sha256', 'value'}, 'invalid runner configuration identity')
    config = validate_config(frozen['value'])
    artifacts.require(frozen['sha256'] == artifacts.identity(config), 'runner configuration digest changed')
    if 'execution_run' in plan or 'execution_images' in plan:
        check_execution_inputs(plan)
    artifacts.require('grouping_policy' not in plan or plan['grouping_policy'] == GROUPING_POLICY,
                      'unsupported grouping policy')
    artifacts.require('runner_policy' not in plan or
                      (plan['mode'] == 'source' and plan['runner_policy'] == PR_RUNNER_POLICY),
                      'unsupported PR runner policy')
    for arch, lane in plan['lanes'].items():
        expected = select_cases(plan, arch, contract, config)
        artifacts.require(lane['selection'] == expected, 'required coverage differs from selected suites')
        artifacts.require(lane['groups'] == allocate(arch, expected, contract, config, plan.get('grouping_policy')),
                          'execution groups differ from deterministic capability allocation')


def matrix(plan, arch):
    artifacts.check_plan(plan)
    if plan['schema'] < 4:
        return [{'id': name, 'runs_on': ['ubuntu-24.04-arm' if arch == 'aarch64' else 'ubuntu-24.04'],
                 'executor': 'native', 'runtime': 'runtime-only' if artifacts.requires_clean_runtime(arch, name) else 'system',
                 'timeout_minutes': 120}
                for name in artifacts.shards(plan['lanes'][arch]['selection'])]
    config = plan['runner_configuration']['value']
    artifacts.require(config == read_config(), 'new execution matrix differs from the trusted framework configuration')
    return [{'id': name, 'runs_on': config['profiles'][group['profile']]['runs_on'],
             'executor': config['profiles'][group['profile']]['executor'], 'runtime': group['runtime'],
             'timeout_minutes': config['profiles'][group['profile']]['resources']['timeout_minutes']}
            for name, group in plan['lanes'][arch]['groups'].items()]


def check_execution_inputs(plan):
    run = plan.get('execution_run', {})
    artifacts.require(set(run) == {'repository', 'run_id', 'run_attempt'} and
                      re.fullmatch(r'kuasar-sandbox/[a-z0-9-]+', run.get('repository', '')) and
                      all(re.fullmatch(r'[1-9][0-9]*', run.get(key, '')) for key in ('run_id', 'run_attempt')),
                      'missing workflow run/attempt identity')
    images = plan.get('execution_images', {})
    artifacts.require(set(images) == set(artifacts.ARCHES), 'missing executor version selection')
    for arch, image in images.items():
        execution_images.validate(plan, arch, image)
    if 'workbench_qualification' in plan:
        artifacts.require(plan['workbench_qualification'] == execution_images.QUALIFICATION
                          and all(image.get('kind') == execution_images.STAGED for image in images.values()),
                          'unsupported Workbench qualification policy')


def bind_execution(plan, selection, run, stage=None):
    if plan['schema'] >= 4:
        artifacts.require(selection['framework_sha'] == plan['framework_sha'], 'executor image framework mismatch')
        plan['execution_run'] = run
        plan['execution_images'] = (execution_images.from_stage(plan, stage) if stage is not None else
                                    {arch: {'reference': selection['reference']} for arch in artifacts.ARCHES})
        if stage is not None:
            plan['workbench_qualification'] = execution_images.QUALIFICATION
        check_execution_inputs(plan)
        artifacts.check_plan(plan)
    return plan


def runner_identity(plan, arch, name):
    group = plan['lanes'][arch]['groups'][name]
    profile = plan['runner_configuration']['value']['profiles'][group['profile']]
    result = {key: os.environ.get(variable, '') for key, variable in (
        ('repository', 'GITHUB_REPOSITORY'), ('run_id', 'GITHUB_RUN_ID'), ('run_attempt', 'GITHUB_RUN_ATTEMPT'),
        ('job', 'GITHUB_JOB'), ('name', 'RUNNER_NAME'), ('os', 'RUNNER_OS'), ('arch', 'RUNNER_ARCH'),
        ('environment', 'EXECUTION_RUNNER_ENVIRONMENT'))}
    check_runner(plan, arch, profile, result)
    return result


def check_runner(plan, arch, profile, runner):
    check_execution_inputs(plan)
    artifacts.require(set(runner) == {'repository', 'run_id', 'run_attempt', 'job', 'name', 'os', 'arch', 'environment'}
                      and all(runner.get(key) == plan['execution_run'][key] for key in ('repository', 'run_id')) and
                      isinstance(runner.get('run_attempt'), str) and
                      re.fullmatch(r'[1-9][0-9]*', runner['run_attempt']) and
                      int(runner['run_attempt']) >= int(plan['execution_run']['run_attempt']) and
                      runner['os'] == 'Linux' and runner['arch'] == {'x86_64': 'X64', 'aarch64': 'ARM64'}[arch] and
                      runner['environment'] == ('github-hosted' if profile['public'] else 'self-hosted') and
                      bool(runner['job']) and bool(runner['name']), 'actual runner differs from the selected execution identity')
    # A partial rerun carries successful producers of this exact plan. Failed
    # or cancelled current jobs are rejected by the workflow gate before collection.
    if (os.environ.get('GITHUB_REPOSITORY') == runner['repository'] and
            os.environ.get('GITHUB_RUN_ID') == runner['run_id']):
        artifacts.require(int(runner['run_attempt']) <= int(os.environ['GITHUB_RUN_ATTEMPT']),
                          'execution receipt belongs to a future workflow attempt')


def check_result(plan, arch, name, result):
    group = plan['lanes'][arch]['groups'][name]
    profile = plan['runner_configuration']['value']['profiles'][group['profile']]
    receipt = result.get('execution', {})
    artifacts.require(receipt.get('profile') == group['profile'] and
                      receipt.get('configuration_sha256') == plan['runner_configuration']['sha256'] and
                      receipt.get('executor') == profile['executor'], 'execution profile/configuration changed')
    check_runner(plan, arch, profile, receipt.get('runner', {}))
    # Import only trusted runtime code, not a prepared candidate implementation.
    import sys
    sys.path.insert(0, str(artifacts.ROOT / 'test/e2e/lib'))
    import capability_probe
    artifacts.require(result.get('capabilities') == {cap: capability_probe.OPERATIONS[cap] for cap in group['requires']},
                      'missing required capability startup evidence')
    if profile['executor'] == 'workbench-system':
        artifacts.require(re.fullmatch(r'sha256:[0-9a-f]{64}', receipt.get('image_id', '')) and
                          receipt.get('reference') == plan['execution_images'][arch]['reference'],
                          'Workbench executor is missing its local image ID or selected version')
        selected = plan['execution_images'][arch]
        if selected.get('kind') == execution_images.STAGED:
            artifacts.require(receipt['image_id'] == selected['image_id'],
                              'product execution used another staged Workbench image')
            if arch == 'x86_64':
                images = result.get('external_images')
                artifacts.require(images == artifacts.external_image_identities(
                    plan['lanes'][arch]['selection']['cases'], arch, images),
                    'product execution has unexpected external image identities')
    else:
        artifacts.require('image_id' not in receipt, 'native execution cannot claim a Workbench image')
    if group['runtime'] == 'runtime-only':
        artifacts.require(result.get('environment', {}).get('image_id') ==
                          result.get('preparation_environment', {}).get('image_id'),
                          'execution must use the transported preparation runtime image')


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', required=True, type=Path)
    parser.add_argument('--selection', required=True, type=Path)
    parser.add_argument('--stage', type=Path)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    bind_execution(plan, json.loads(args.selection.read_text()),
                   {key: os.environ.get(variable, '') for key, variable in (
                       ('repository', 'GITHUB_REPOSITORY'), ('run_id', 'GITHUB_RUN_ID'), ('run_attempt', 'GITHUB_RUN_ATTEMPT'))}, args.stage)
    args.plan.write_bytes(artifacts.canonical(plan) + b'\n')
