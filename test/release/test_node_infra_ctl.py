#!/usr/bin/env python3
"""Deployment journal and ownership regression tests; not runtime acceptance."""
import importlib.machinery
import importlib.util
from itertools import product
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
loader = importlib.machinery.SourceFileLoader('node_infra_ctl', str(ROOT / 'node-infra/deploy/bin/node-infra-ctl'))
spec = importlib.util.spec_from_loader(loader.name, loader)
ctl = importlib.util.module_from_spec(spec)
loader.exec_module(ctl)


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.addCleanup(self.temporary.cleanup)
        for key, value in [('STATE', 'state'), ('RUN', 'run'), ('QUADLETS', 'quadlets'),
                           ('SYSTEMD', 'systemd'), ('RELEASES', 'releases')]:
            p = patch.object(ctl, key, self.root / value)
            p.start()
            self.addCleanup(p.stop)
        self.node = ctl.Instance('test')
        self.node.directory.mkdir(parents=True)

    def rendered(self):
        text = (ROOT / 'node-infra/deploy/templates/node-infra.container').read_text()
        for key, value in {'NAME': 'test', 'IMAGE': 'sha256:' + '1' * 64,
                           'NETNS': '/run/netns/test', 'CONFIG_ROOT': '/etc/node-infra/instances/test',
                           'DATA_ROOT': '/var/lib/node-infra/instances/test/data',
                           'RUN_ROOT': str(ctl.RUN / 'test')}.items():
            text = text.replace('@' + key + '@', value)
        return text.replace('/var/lib/node-infra/instances/test/recovery', str(self.node.recovery))

    def test_docker_start_normalizes_only_default_oom_switch(self):
        created = {'Id': 'a' * 64, 'Image': 'sha256:' + 'b' * 64,
                   'Config': {'Entrypoint': ['/init']},
                   'HostConfig': {'OomKillDisable': False, 'Memory': 1024, 'Binds': ['/owned:/run/netns:rw,rslave']}}
        started = {**created, 'HostConfig': {**created['HostConfig'], 'OomKillDisable': None}}
        self.assertEqual(ctl.DockerInstance.fingerprint(created), ctl.DockerInstance.fingerprint(started))
        for key, value in (('OomKillDisable', True), ('Memory', 2048), ('Binds', ['/foreign:/run/netns:rw,rslave'])):
            changed = {**started, 'HostConfig': {**started['HostConfig'], key: value}}
            self.assertNotEqual(ctl.DockerInstance.fingerprint(created), ctl.DockerInstance.fingerprint(changed))
        self.assertIsNone(started['HostConfig']['OomKillDisable'])

    def test_borrowed_main_device_never_enters_handoff_journal(self):
        shared = dict(name='eth0', mac='02:00:00:00:00:01', ifindex=2, addresses=['192.0.2.1/32'])
        descriptor = dict(schema=3, transit={'name': ''}, shared_transit=shared)
        device = dict(ifname='eth0', flags=['UP'], ifindex=2, address=shared['mac'])
        self.assertIsNone(ctl.check_transit(descriptor, [device]))
        with self.assertRaisesRegex(ValueError, 'fragment reassembly'):
            ctl.check_transit(dict(descriptor, egress={'shared_interfaces': ['out0', 'eth0']}), [device])
        self.assertIsNone(ctl.check_transit(dict(descriptor, egress={'shared_interfaces': ['out0']}), [device]))
        for links in ([], [dict(device, flags=[])], [dict(device, ifindex=3)], [dict(device, address='other')]):
            with self.assertRaises(ValueError):
                ctl.check_transit(descriptor, links)
        for bad in (dict(descriptor, schema=2), dict(descriptor, transit={'name': 'eth0'}),
                    dict(descriptor, egress={'link': {'name': 'local'}})):
            with self.assertRaises(ValueError):
                ctl.check_transit(bad, [device])

    def test_shared_egress_generation_retains_dedicated_transit_contract(self):
        managed = dict(schema=3, transit={'name': 'egress-tx'},
                       egress={'link': {'gateway_netns': 'egress'}, 'shared_interfaces': ['out0']})
        external = dict(name='egress', external=True, input_inode=123, input_device=4)
        for inputs in ([], [dict(external, name='other')], [dict(external, external=False)],
                       [dict(external, input_inode=0)], [external, external]):
            with self.assertRaisesRegex(ValueError, 'external gateway namespace'):
                ctl.check_transit(dict(managed, namespaces=inputs), [])
        managed['namespaces'] = [external]
        self.assertIsNone(ctl.check_transit(managed, []))
        dedicated = dict(managed, schema=2, egress={'link': managed['egress']['link']})
        for descriptor in (managed, dedicated):
            with self.assertRaisesRegex(ValueError, 'distinct network namespace'):
                ctl.check_transit(dict(descriptor, main_netns_inode=123), [])
            self.assertIsNone(ctl.check_transit(dict(descriptor, main_netns_inode=124), []))
        with self.assertRaises(ValueError):
            ctl.check_transit(managed, [{'ifname': 'egress-tx'}])
        for version in (1, 2):
            with self.assertRaises(ValueError):
                ctl.check_transit(dict(managed, schema=version), [])
        standalone = dict(managed, egress={'shared_interfaces': ['out0']})
        link = {'ifname': 'egress-tx', 'address': '02:00:00:00:00:02', 'flags': []}
        self.assertEqual(ctl.check_transit(standalone, [link]), link)
        with self.assertRaises(ValueError):
            ctl.check_transit(standalone, [dict(link, flags=['UP'])])

    def test_host_and_explicit_namespace_bindings(self):
        host = ctl.bindings(self.rendered(), 'test')
        self.assertEqual((host['network'], host['netns']), ('host', '/proc/self/ns/net'))
        isolated = ctl.bindings(self.rendered().replace('Network=host', 'Network=ns:/run/netns/custom'), 'test')
        self.assertEqual(isolated['netns'], '/run/netns/custom')
        for network in ('none', 'bridge', 'ns:relative', 'ns:/tmp/../net', 'ns:/proc/self/ns/net',
                        'host\nNetwork=host'):
            with self.subTest(network=network), self.assertRaises(ValueError):
                ctl.bindings(self.rendered().replace('Network=host', 'Network=' + network), 'test')

    def test_mixed_mode_and_old_control_group_source_remain_readable(self):
        for mode in ('mixed', 'control-group'):
            with self.subTest(mode=mode):
                ctl.bindings(self.rendered().replace('KillMode=mixed', 'KillMode=' + mode), 'test')
        for mode in ('process', 'none'):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                ctl.bindings(self.rendered().replace('KillMode=mixed', 'KillMode=' + mode), 'test')

    def check_fixture(self, network, transit, *, up=False, missing=False, wrong_namespace=False, gateway=None):
        selected = {'network': network, 'netns': '/proc/self/ns/net', 'image': 'image', 'volumes': [], 'values': {}}
        descriptor = {'transit': {'name': 'uplink' if transit else ''},
                      'main_netns_inode': Path('/proc/self/ns/net').stat().st_ino + int(wrong_namespace)}
        if gateway is not None:
            descriptor.update(schema=3, transit={'name': 'egress-tx'}, namespaces=gateway,
                              egress={'link': {'gateway_netns': 'egress'}, 'shared_interfaces': ['out0'],
                                      'runtime_dir': '/run/connector-egress/local'})
        links = [{'ifname': 'lo', 'flags': ['UP']}, {'ifname': 'arbitrary-ingress', 'flags': ['UP']}]
        if transit and not missing:
            links.append({'ifname': 'uplink', 'flags': ['UP'] if up else [], 'address': '02:00:00:00:00:01'})

        def command(*args, **kwargs):
            if args[:2] == ('podman', 'version'):
                output = '4.9.3'
            elif args[0] == 'nsenter':
                output = json.dumps(links)
            elif args[-1] == 'preflight':
                self.assertIn('--network=' + network, args)
                output = json.dumps(descriptor)
            elif args[-1] == 'budget':
                output = '{}'
            elif args[-1] == 'validate':
                output = ''
            else:
                self.fail('unexpected command: ' + repr(args))
            return types.SimpleNamespace(stdout=output, returncode=0)

        with patch.object(self.node, 'installed', return_value={'tool': '/release/bin/node-infra-ctl', 'image': 'image'}), \
             patch.object(self.node, 'source', return_value=selected), \
             patch.object(self.node, 'owned_container', return_value=None), \
             patch.object(ctl, 'json_file', return_value={}), \
             patch.object(ctl, 'image_identity', return_value='image'), \
             patch.object(Path, 'is_dir', return_value=True), patch.object(Path, 'is_file', return_value=True), \
             patch.object(Path, 'is_char_device', return_value=True), \
             patch.object(ctl, 'mount_at', return_value={'type': 'nsfs'}), \
             patch.object(ctl, 'run', side_effect=command):
            return self.node.check()

    def test_shared_gateway_check_requires_provider_in_selected_namespace(self):
        for network in ('host', 'ns:/run/netns/custom'):
            with self.subTest(network=network):
                with self.assertRaisesRegex(ValueError, 'external gateway namespace'):
                    self.check_fixture(network, False, gateway=[])
                provider = dict(name='egress', external=True, input_inode=13, input_device=4)
                _, _, device = self.check_fixture(network, False, gateway=[provider])
                self.assertIsNone(device)

    def test_cleanup_sees_image_below_optional_mount(self):
        selected = {'volumes': ['/site:/var/lib/node-infra:rw', '/inputs:/run/other:ro',
                                '/file:/run/gw/owner.lock:rw']}
        for adapter in (ctl.Instance, ctl.DockerInstance):
            node = adapter('test')
            for path in ('/var/lib/node-infra', '/var/lib/node-infra/gw', '/var/run/other/gw', '/run/gw'):
                desc = {'egress': {'link': {'gateway_netns': 'gw'}, 'runtime_dir': path}}
                with self.subTest(runtime=node.runtime, path=path), patch.object(ctl, 'run') as command:
                    node.check_recovery_paths(selected, desc, 'image')
                    command.assert_called_once_with(node.runtime, 'run', '--rm', '--pull=never',
                                                    '--network=none', '--entrypoint=' + ctl.RUNTIME,
                                                    'image', 'check-cleanup-dir', path)
                    command.side_effect = RuntimeError('unusable image directory')
                    with self.assertRaisesRegex(RuntimeError, 'unusable image'):
                        node.check_recovery_paths(selected, desc, 'image')
            with patch.object(ctl, 'run') as command:
                node.check_recovery_paths(selected, {'egress': {'runtime_dir': '/var/lib/node-infra'}}, 'image')
                desc['egress']['runtime_dir'] = '/var/lib/node-infra-other'
                node.check_recovery_paths(selected, desc, 'image')
                command.assert_not_called()

    def test_host_prepare_binds_preflight_digest(self):
        for adapter in (ctl.Instance, ctl.DockerInstance):
            node = adapter(adapter.__name__.lower())
            node.directory.mkdir(parents=True, exist_ok=True)
            descriptor = {'transit': {'name': 'net1'}}
            transit = {'ifname': 'net2', 'address': '02:00:00:00:00:01', 'ifindex': 42}
            selected = {'netns': '/proc/self/ns/net', 'network': 'host', 'volumes': []}
            installed = dict(owner='test', image='image', tool='helper', container_id='test', daemon='local')

            def mount(applied, path, *args):
                if path.name == 'primary':
                    applied['primary_inode'] = path.stat().st_ino

            with self.subTest(runtime=node.runtime), patch.object(node, 'check', return_value=(selected, descriptor, transit)), \
                    patch.object(node, 'installed', return_value=installed), patch.object(node, 'group', return_value='test'), \
                    patch.object(node, 'initial_handles', return_value={}), patch.object(node, 'create_mount', side_effect=mount), \
                    patch.object(ctl, 'private_directory', side_effect=lambda p: p.mkdir(parents=True, exist_ok=True)), \
                    patch.object(ctl, 'run'), patch.object(node, 'run_helper', side_effect=ValueError('changed since preflight')) as helper:
                with self.assertRaisesRegex(ValueError, 'configuration digest'):
                    node.prepare()
                helper.assert_not_called()
                self.assertFalse(node.applied.exists())
                descriptor['config_sha256'] = 'a' * 64
                with self.assertRaisesRegex(ValueError, 'dedicated transit identity'):
                    node.prepare()
                helper.assert_not_called()
                self.assertFalse(node.applied.exists())
                descriptor['namespaces'] = [dict(name='mgmt', external=True, input_device=7, input_inode=23)]
                transit['ifname'] = 'net1'

                selected['primary_inode'] = Path('/proc/self/ns/net').stat().st_ino
                with self.assertRaisesRegex(ValueError, 'changed since preflight'):
                    node.prepare()
                self.assertIn('--expected-config-sha256=' + descriptor['config_sha256'], helper.call_args.args)
                self.assertIn('--expected-transit=42/02:00:00:00:00:01', helper.call_args.args)
                self.assertIn('--expected-inputs={"mgmt":[7,23]}', helper.call_args.args)
                self.assertFalse(ctl.json_file(node.applied)['transit_handoff'])
                self.assertFalse(node.connector.exists())
                self.assertEqual(ctl.json_file(node.applied)['state'], 'preparing')

    def test_prepare_receipt_matches_handoff(self):
        external = dict(name='gw', external=True, input_device=7, input_inode=23)
        descriptor = dict(config_sha256='a' * 64, namespaces=[external])
        applied = dict(descriptor=descriptor, transit=dict(ifname='net1', ifindex=42, address='02:00:00:00:00:01'))
        record = dict(descriptor, state='prepared', transit=dict(name='net1', original_ifindex=42, mac='02:00:00:00:00:01'),
                      namespaces=[dict(external, device=7, inode=23)])
        ctl.check_prepared_inputs(applied, record)
        with self.assertRaisesRegex(ValueError, 'namespace inventory'):
            ctl.check_prepared_inputs(applied, dict(record, namespaces=[]))
        with self.assertRaisesRegex(ValueError, 'has not prepared'):
            ctl.check_prepared_inputs(applied, dict(record, state='preparing'))
        for field, value in [('original_ifindex', 43), ('name', 'net2'), ('mac', '02:00:00:00:00:02')]:
            with self.assertRaisesRegex(ValueError, 'dedicated transit changed'):
                ctl.check_prepared_inputs(applied, dict(record, transit={**record['transit'], field: value}))
        for field in ('input_device', 'input_inode', 'device', 'inode'):
            with self.assertRaisesRegex(ValueError, 'external namespace'):
                ctl.check_prepared_inputs(applied, dict(record, namespaces=[{**record['namespaces'][0], field: 100}]))

    def test_transit_cleanup_receipt(self):
        applied = dict(transit_generation='g1')
        record = dict(generation='g1', state='cleaned', transit=dict(handoff_pending=True))
        self.assertTrue(ctl.transit_never_activated(applied, record))
        self.assertFalse(ctl.transit_never_activated({}, record))
        for update in (dict(generation='g2'), dict(state='prepared'), dict(transit={}),
                       dict(transit=dict(handoff_pending=False))):
            self.assertFalse(ctl.transit_never_activated(applied, {**record, **update}))

    def test_rejection_before_transit_handoff(self):
        for prepared in (False, True):
            self.verify_pending_release(prepared)

    def verify_pending_release(self, prepared):
        for runtime in (ctl.Instance, ctl.DockerInstance):
            node = runtime(runtime.__name__.lower())
            primary = node.run / 'primary'
            ctl.save(node.run / 'owner.json', dict(owner='ours', generation='g1'))
            primary.touch()
            mounts = {str(primary): dict(type='nsfs', id='1')}
            applied = dict(state='preparing', owner='ours', generation='g1', runtime=node.runtime,
                           boot_id=ctl.boot_id(), tool=str(Path(ctl.__file__).resolve()), mounts=mounts,
                           primary_inode=primary.stat().st_ino, transit_handoff=False,
                           transit=dict(ifname='old', address='02:00:00:00:00:01'))
            if prepared:
                applied.update(state='prepared', image='pinned', transit_handoff=True, transit_generation='inner')
                ctl.save(node.connector, dict(state='cleaned', generation='inner', transit=dict(handoff_pending=True)))
            ctl.save(node.applied, applied)
            interrupted = False

            def command(*args):
                nonlocal interrupted
                self.assertEqual(args[0], 'umount')
                if not interrupted:
                    interrupted = True
                    raise ValueError('interrupted unmount')
                mounts.pop(str(args[1]))

            with self.subTest(runtime=node.runtime, prepared=prepared), patch.object(node, 'installed', return_value={'owner': 'ours'}), \
                    patch.object(node, 'owned_container', return_value=None), patch.object(node, 'consumers_gone'), \
                    patch.object(node, 'run_helper'), patch.object(node, 'inspect', return_value=True), \
                    patch.object(ctl, 'run', side_effect=command), \
                    patch.object(ctl, 'mount_at', side_effect=lambda p: mounts.get(str(p), {})):
                with self.assertRaisesRegex(ValueError, 'interrupted unmount'):
                    node.recover()
                self.assertEqual(ctl.json_file(node.applied)['state'], 'releasing')
                self.assertFalse(ctl.json_file(node.applied)['transit_handoff'])
                node.recover()
                node.recover()
                self.assertEqual(ctl.json_file(node.applied)['state'], 'cleaned')
                self.assertFalse(node.run.exists())

    def test_interrupted_runtime_owner_publication(self):
        for runtime in (ctl.Instance, ctl.DockerInstance):
            for step in ('before', 'staged', 'published', 'unknown'):
                with self.subTest(runtime=runtime.runtime, step=step):
                    self.interrupt_owner(runtime, step)

    def interrupt_owner(self, runtime, step):
        node = runtime(runtime.runtime + '-' + step)
        node.directory.mkdir(parents=True)
        node.run.mkdir(parents=True)
        if runtime is ctl.DockerInstance:
            for name in ('bpf', 'netns'):
                (node.run / name).mkdir()
        installed = dict(owner='test', tool=str(Path(ctl.__file__).resolve()),
                         daemon='local', container_id='test', image='image')
        selected = dict(netns='/proc/self/ns/net', primary_inode=1, network='host', volumes=[])
        descriptor = {'config_sha256': 'a' * 64}
        replace = os.replace

        def interrupt(src, dst):
            if dst == node.applied and step == 'before':
                replace(src, dst)
                os._exit(41)
            if dst == node.run / 'owner.json':
                if step == 'published':
                    replace(src, dst)
                os._exit(41)
            replace(src, dst)

        with patch.object(node, 'check', return_value=(selected, descriptor, None)), \
                patch.object(node, 'installed', return_value=installed), patch.object(node, 'group', return_value='test'), \
                patch.object(ctl, 'private_directory', side_effect=lambda p: p.mkdir(parents=True, exist_ok=True)), \
                patch.object(node, 'owned_container', return_value=None), patch.object(node, 'consumers_gone'), \
                patch.object(ctl, 'mount_at', return_value={}), patch.object(ctl, 'run') as command:
            pid = os.fork()
            if pid == 0:
                try:
                    with patch.object(ctl.os, 'replace', side_effect=interrupt):
                        node.prepare()
                finally:
                    os._exit(42)
            self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 41)
            applied = ctl.json_file(node.applied)
            self.assertEqual(applied['state'], 'preparing')
            staging = node.run.parent / '.owner-staging'
            if step == 'staged':
                original, = staging.iterdir()
                # A different generation and unknown files share this private directory.
                other = staging / '.owner.jsonother123'
                other.write_text(json.dumps(dict(owner=applied['owner'], generation='other')))
                payload = original.read_bytes()
                prefix = original.name.rsplit('-', 1)[0]
                unknown = staging / (prefix + '-unknown1')
                unknown.write_bytes(b'?' * len(payload))
                peer = staging / original.name.replace(node.name, 'peer', 1)
                peer.write_bytes(payload)
                linked = staging / (prefix + '-symlink1')
                linked.symlink_to(peer)
                shared = staging / (prefix + '-hardlink')
                os.link(peer, shared)
                preserved = {unknown, other, peer, linked, shared}
                for _ in range(2):
                    pid = os.fork()
                    if pid == 0:
                        try:
                            with patch.object(ctl.os, 'replace', side_effect=interrupt):
                                node.recover()
                        finally:
                            os._exit(42)
                    self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 41)
                    self.assertEqual(len(set(staging.iterdir()) - preserved), 1)
            if step == 'unknown':
                foreign = node.run / '.owner.jsonunknown'
                foreign.write_text('unrelated')
                with self.assertRaisesRegex(ValueError, 'unowned'):
                    node.recover()
                self.assertEqual(foreign.read_text(), 'unrelated')
                foreign.unlink()
            node.recover()
            node.recover()
            self.assertEqual(ctl.json_file(node.applied)['state'], 'cleaned')
            self.assertFalse(node.run.exists())
            command.assert_not_called()
            if step == 'staged':
                self.assertEqual(set(staging.iterdir()), preserved)
                self.assertTrue(linked.is_symlink())
                self.assertTrue(shared.samefile(peer))
                self.assertEqual(peer.read_bytes(), payload)
                self.assertEqual(unknown.read_bytes(), b'?' * len(payload))
                self.assertEqual(ctl.json_file(other)['generation'], 'other')
                for path in preserved:
                    path.unlink()
            else:
                self.assertFalse(list(staging.iterdir()))

    def test_private_shared_gateway_journal_before_prepare(self):
        self.node.recovery.mkdir()
        actual = Path.stat
        for adapter in (ctl.Instance, ctl.DockerInstance):
            node = adapter('test')
            for mode, uid in ((0o700, 0), (0o750, 0), (0o755, 0), (0o700, 1)):
                def stat(path, *args, **kwargs):
                    info = actual(path, *args, **kwargs)
                    if path == node.recovery:
                        return types.SimpleNamespace(st_uid=uid, st_mode=0o040000 | mode)
                    return info
                with self.subTest(runtime=node.runtime, mode=mode, uid=uid), patch.object(Path, 'stat', stat):
                    node.check_recovery_paths({}, {'egress': {}}, 'image')
                    desc = {'egress': {'shared_interfaces': ['out0']}}
                    if mode == 0o700 and uid == 0:
                        node.check_recovery_paths({}, desc, 'image')
                    else:
                        with self.assertRaisesRegex(ValueError, '0700'):
                            node.check_recovery_paths({}, desc, 'image')
                    self.assertFalse(node.run.exists())

    def test_check_four_combinations_without_fixed_ingress(self):
        for network in ('host', 'ns:/run/netns/custom'):
            for transit in (False, True):
                with self.subTest(network=network, transit=transit):
                    selected, descriptor, device = self.check_fixture(network, transit)
                    self.assertEqual(selected['primary_inode'], descriptor['main_netns_inode'])
                    self.assertEqual(bool(device), transit)

    def test_check_rejects_missing_up_and_wrong_namespace(self):
        for network in ('host', 'ns:/run/netns/custom'):
            for options in ({'up': True}, {'missing': True}, {'wrong_namespace': True}):
                with self.subTest(network=network, options=options), self.assertRaises(ValueError):
                    self.check_fixture(network, True, **options)

    def test_status_keeps_shape_when_pid_namespace_disappears(self):
        primary = self.node.run / 'primary'
        primary.parent.mkdir(parents=True)
        primary.touch()
        ctl.save(self.node.applied, {'state': 'running', 'boot_id': ctl.boot_id(),
                                    'primary_inode': primary.stat().st_ino})
        # /proc/0 cannot exist: model inspect racing with the container's exit.
        container = {'Id': 'immutable', 'State': {'Running': True, 'Pid': 0}, 'Image': 'image'}
        with patch.object(self.node, 'installed', return_value={'image': 'image'}), \
             patch.object(self.node, 'owned_container', return_value=container), \
             patch.object(self.node, 'service_state', return_value='deactivating'), \
             patch.object(ctl, 'run', return_value=types.SimpleNamespace(returncode=1, stdout='', stderr='exited')):
            result = self.node.status()
        self.assertFalse(result['ready'])
        self.assertTrue(result['container']['running'])
        self.assertIn('pending', result['recovery'])
        self.assertEqual(result['checks'][0]['status'], 'fail')

    def test_recover_optional_transit_and_legacy_records(self):
        for network in ('host', 'ns:/run/netns/custom', None):
            for transit in (None, {'ifname': 'uplink', 'address': '02:00:00:00:00:01'}):
                with self.subTest(network=network, transit=transit):
                    primary = self.node.run / 'primary'
                    ctl.save(self.node.run / 'owner.json', {'owner': 'ours', 'generation': 'g1'})
                    primary.touch()
                    mounts = {str(primary): {'type': 'nsfs', 'id': '1'}}
                    applied = {'schema': 1, 'state': 'prepared', 'owner': 'ours', 'generation': 'g1',
                               'boot_id': ctl.boot_id(), 'tool': str(Path(ctl.__file__).resolve()),
                               'mounts': dict(mounts), 'primary_inode': primary.stat().st_ino, 'transit': transit}
                    if network is not None:
                        applied['network'] = network
                    ctl.save(self.node.applied, applied)
                    calls = []

                    def command(*args, **kwargs):
                        calls.append(args)
                        if args[0] == 'umount':
                            mounts.pop(str(args[1]))
                        else:
                            self.assertEqual(args[0], 'nsenter')
                            self.assertIsNotNone(transit)
                            self.assertEqual(args[-1], 'uplink')
                        return types.SimpleNamespace(stdout=json.dumps([dict(transit or {}, flags=[])]), returncode=0)

                    with patch.object(self.node, 'installed', return_value={'owner': 'ours'}), \
                         patch.object(self.node, 'owned_container', return_value=None), \
                         patch.object(self.node, 'consumers_gone'), \
                         patch.object(self.node, 'source', side_effect=AssertionError('must use old inputs')), \
                         patch.object(ctl, 'mount_at', side_effect=lambda path: mounts.get(str(path), {})), \
                         patch.object(ctl, 'run', side_effect=command):
                        self.node.recover()
                        self.node.recover()
                    self.assertEqual(ctl.json_file(self.node.applied)['state'], 'cleaned')
                    self.assertEqual(sum(call[0] == 'nsenter' for call in calls), int(transit is not None))
                    self.assertFalse(self.node.run.exists())

    def test_native_repeated_sections_and_reset(self):
        values = ctl.unit_values('[Container]\nVolume=/a:/a:ro\n[Service]\nCPUQuota=100%\n'
                                 '[Container]\nVolume=\nVolume=/b:/b:ro\n')
        self.assertEqual(values['Container', 'Volume'], ['/b:/b:ro'])
        self.assertEqual(ctl.one(values, 'Service', 'CPUQuota'), '100%')

    def test_template_contract_and_immutable_identity(self):
        self.assertEqual(ctl.bindings(self.rendered(), 'test')['image'], 'sha256:' + '1' * 64)
        for replacement in ('latest', 'sha256:123', 'repo:version'):
            with self.assertRaisesRegex(ValueError, 'immutable|config ID'):
                ctl.bindings(self.rendered().replace('sha256:' + '1' * 64, replacement), 'test')

    def test_rejects_overlapping_or_foreign_recovery_mount(self):
        for volume in ('/tmp:/run:rw', '/tmp:/run/netns/unrelated:rw', '/tmp:/sys/fs/bpf:rw'):
            with self.assertRaises(ValueError):
                ctl.bindings(self.rendered() + '\n[Container]\nVolume=' + volume, 'test')
        with self.assertRaises(ValueError):
            ctl.bindings(self.rendered().replace(str(self.node.recovery), '/var/lib/foreign'), 'test')
        with self.assertRaisesRegex(ValueError, 'recovery volume'):
            ctl.bindings(self.rendered().replace('rw,rslave', 'rw,rshared'), 'test')

    def test_recovery_mount_source_aliases(self):
        text = self.rendered()
        source = self.node.run / 'netns'
        with self.assertRaisesRegex(ValueError, 'reuses recovery source'):
            ctl.bindings(text + f'\n[Container]\nVolume={source}:/run/site-netns:rw', 'test')
        ctl.bindings(text + f'\n[Container]\nVolume={self.root}/site:/run/site-netns:rw', 'test')
        docker = ctl.DockerInstance('test')
        config = dict(Entrypoint=['/sbin/init'], User='', StopSignal='SIGRTMIN+3')
        host = dict(NetworkMode='host', Privileged=True, CgroupnsMode='private', PidMode='',
                    AutoRemove=False, RestartPolicy={'Name': 'no'}, CgroupParent='/node-infra-test')
        mounts = [dict(Type='bind', Source=str(src), Destination=dst, RW=True, Propagation='rslave')
                  for src, dst in [(docker.recovery, '/run/node-infra/recovery'), (source, '/run/netns'),
                                   (docker.run / 'bpf', '/sys/fs/bpf'), (self.root / 'data', '/var/lib/node-infra'),
                                   (source, '/run/site-netns')]]
        data = dict(HostConfig=host, Config=config, Image='image', Mounts=mounts)
        with patch.object(docker, 'inspect', return_value={'Config': config}):
            with self.assertRaisesRegex(ValueError, 'reuses recovery source'):
                docker.native_bindings(data, {'driver': 'cgroupfs'})
            mounts[-1]['Source'] = str(self.root / 'site')
            internal = '/run/node-infra-primary'
            for target in (internal, internal + '/child', '/run/site/../node-infra-primary', internal + '/'):
                mounts[-1]['Destination'] = target
                with self.subTest(target=target), self.assertRaisesRegex(ValueError, 'node-infra-primary'):
                    docker.native_bindings(data, {'driver': 'cgroupfs'})
            mounts[-1]['Destination'] = internal + '-site'
            selected = docker.native_bindings(data, {'driver': 'cgroupfs'})
            args, _ = docker.helper_arguments(['--network=ns:' + str(docker.run / 'primary'), *selected['volumes']])
            self.assertEqual(sum(':' + internal + ':' in arg for arg in args), 1)
            ctl.bindings(text + f'\n[Container]\nVolume={self.root}/site:{internal}:rw', 'test')
            mounts[-1]['Destination'] = '/run/site-netns'

            def quadlet(src, mode):
                ctl.bindings(text + f'\n[Container]\nVolume={src}:/run/site:{mode}', 'test')

            def container(src, mode):
                mounts[-1].update(Source=str(src), RW=mode == 'rw')
                docker.native_bindings(data, {'driver': 'cgroupfs'})

            runtime = self.node.run
            for existing in (False, True):
                if existing:
                    runtime.mkdir(parents=True)
                for load in (quadlet, container):
                    with self.subTest(adapter=load.__name__, existing=existing):
                        for parent in (runtime, runtime.parent, runtime.parent.parent):
                            with self.assertRaisesRegex(ValueError, 'instance runtime'):
                                load(parent, 'rw')
                        load(runtime, 'ro')
                        load(runtime.with_name(runtime.name + '-data'), 'rw')

    def test_names_and_paths_cannot_escape_owner(self):
        for name in ('../x', '', 'x.service', '-x', 'x y', 'x' * 41):
            with self.assertRaises(ValueError):
                ctl.Instance(name)
        for value in ('/tmp/../etc', '/tmp/%n', '/tmp/$HOME', 'relative', '/tmp/a:b'):
            with self.assertRaises(ValueError):
                ctl.safe_path(value)
        link = self.root / 'link'
        link.symlink_to(self.root)
        with self.assertRaises(ValueError):
            ctl.safe_path(str(link / 'child'))

    def test_foreign_container_never_adopted(self):
        with patch.object(ctl, 'inspect', return_value={'Config': {'Labels': {ctl.LABEL: 'foreign'}}}):
            with self.assertRaisesRegex(ValueError, 'foreign container'):
                self.node.owned_container({'owner': 'ours'})

    def test_recovery_uses_pinned_old_tool(self):
        applied = {'schema': 1, 'state': 'running', 'owner': 'ours', 'tool': '/opt/old/bin/node-infra-ctl'}
        ctl.save(self.node.applied, applied)
        with patch.object(self.node, 'installed', return_value={'owner': 'ours'}), \
             patch.object(ctl.os, 'execv', side_effect=SystemExit) as execute:
            with self.assertRaises(SystemExit):
                self.node.recover()
            execute.assert_called_once_with(applied['tool'], [applied['tool'], 'recover', '--name', 'test'])

    def test_recovery_keeps_original_tool_image_and_nonempty_mounts(self):
        for adapter in (ctl.Instance, ctl.DockerInstance):
            for mount in ('netns', 'bpf', 'runtime'):
                with self.subTest(runtime=adapter.runtime, mount=mount):
                    self.check_retained_cleanup(adapter, mount)

    def check_retained_cleanup(self, adapter, mount):
        node = adapter(adapter.runtime + '-' + mount)
        node.lock_fd = -1  # No subprocess runs in this command-selection test.
        primary = node.run / 'primary'
        tool = '/opt/old/bin/node-infra-ctl'
        old, new = 'sha256:' + '1' * 64, 'sha256:' + '2' * 64
        ctl.save(node.run / 'owner.json', {'owner': 'ours', 'generation': 'g1'})
        primary.touch()
        ctl.save(node.applied, dict(schema=1, state='prepared', owner='ours', generation='g1',
                                    boot_id=ctl.boot_id(), runtime=node.runtime, tool=tool, image=old,
                                    mounts={}, primary_inode=primary.stat().st_ino))
        ctl.save(node.connector, {'state': 'prepared'})
        leftover = (node.run if mount == 'runtime' else node.run / mount) / 'gw-data'
        leftover.mkdir(parents=True)
        installed = dict(owner='ours', image=new)
        with patch.object(node, 'installed', return_value=installed), \
             patch.object(ctl.os, 'execv', side_effect=SystemExit) as execute:
            with self.assertRaises(SystemExit):
                node.recover()
            args = [tool, 'recover', '--name', node.name]
            if node.runtime == 'docker':
                args += ['--runtime', 'docker']
            execute.assert_called_once_with(tool, args)

        helpers = {}
        creates = []

        def inspect(kind, identity):
            if kind == 'image':
                self.assertEqual(identity, old)
                return {'Id': old}
            return helpers.get(identity)

        def command(runtime, operation, *args, **kwargs):
            self.assertEqual(runtime, node.runtime)
            if operation == 'create':
                creates.append(args)
                self.assertIn(old, args)
                self.assertNotIn(new, args)
                self.assertIn('cleanup', args)
                labels = dict(args[i+1].split('=', 1) for i, v in enumerate(args) if v == '--label')
                helpers[args[args.index('--name')+1]] = dict(Id='id', Image=old, Config=dict(Labels=labels))
            elif operation == 'start':
                ctl.save(node.connector, {'state': 'cleaned'})
            else:
                self.assertEqual(operation, 'rm')
                helpers.clear()

        with patch.object(ctl, '__file__', tool), patch.object(node, 'installed', return_value=installed), \
             patch.object(node, 'owned_container', return_value=None), patch.object(node, 'consumers_gone'), \
             patch.object(ctl, 'mount_at', return_value=None), patch.object(node, 'inspect', side_effect=inspect), \
             patch.object(ctl, 'run', side_effect=command):
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, 'owned recovery resources remain'):
                    node.recover()
                self.assertTrue(leftover.is_dir())
                self.assertTrue((node.run / 'owner.json').is_file())
                self.assertNotEqual(ctl.json_file(node.applied)['state'], 'cleaned')
            leftover.rmdir()
            node.recover()
            node.recover()
        self.assertEqual(len(creates), 3)
        self.assertFalse(node.run.exists())
        self.assertEqual(ctl.json_file(node.applied)['state'], 'cleaned')

    def test_live_consumer_failure_retains_every_recovery_input(self):
        applied = {'schema': 1, 'state': 'running', 'owner': 'ours', 'tool': str(Path(ctl.__file__).resolve())}
        ctl.save(self.node.applied, applied)
        self.node.recovery.mkdir()
        ctl.save(self.node.connector, {'state': 'running'})
        with patch.object(self.node, 'installed', return_value={'owner': 'ours'}), \
             patch.object(self.node, 'owned_container', return_value=None), \
             patch.object(self.node, 'consumers_gone', side_effect=ValueError('still populated')), \
             patch.object(ctl, 'run') as command:
            with self.assertRaisesRegex(ValueError, 'populated'):
                self.node.recover()
            command.assert_not_called()
        self.assertEqual(ctl.json_file(self.node.connector)['state'], 'running')
        self.assertIn('populated', ctl.json_file(self.node.applied)['error'])
        self.assertEqual(ctl.json_file(self.node.applied)['state'], 'running')

    def test_reboot_does_not_apply_old_record_to_new_namespace(self):
        applied = {'schema': 1, 'state': 'running', 'owner': 'ours', 'generation': 'old',
                   'boot_id': 'old-boot', 'tool': str(Path(ctl.__file__).resolve())}
        ctl.save(self.node.applied, applied)
        self.node.recovery.mkdir()
        ctl.save(self.node.connector, {'state': 'running', 'main_netns_inode': 123})
        with patch.object(self.node, 'installed', return_value={'owner': 'ours'}), \
             patch.object(self.node, 'owned_container', return_value=None), \
             patch.object(self.node, 'consumers_gone'), patch.object(ctl, 'run') as command:
            self.node.recover()
            command.assert_not_called()
        self.assertEqual(ctl.json_file(self.node.applied)['state'], 'cleaned')
        self.assertTrue((self.node.directory / 'history/old/connector.json').is_file())

    def test_reboot_with_retained_handles_refuses_cleanup(self):
        applied = {'schema': 1, 'state': 'running', 'owner': 'ours', 'generation': 'old',
                   'boot_id': 'old-boot', 'tool': str(Path(ctl.__file__).resolve())}
        ctl.save(self.node.applied, applied)
        self.node.run.mkdir(parents=True)
        with patch.object(self.node, 'installed', return_value={'owner': 'ours'}), \
             patch.object(self.node, 'owned_container', return_value=None), patch.object(self.node, 'consumers_gone'):
            with self.assertRaisesRegex(ValueError, 'after reboot'):
                self.node.recover()
        self.assertEqual(ctl.json_file(self.node.applied)['state'], 'running')

    def test_reboot_archive_retries_each_interruption(self):
        for boundary in ('directory', 'connector', 'gateway', 'current-record'):
            with self.subTest(boundary=boundary):
                node = ctl.Instance(boundary)
                node.directory.mkdir()
                applied = {'schema': 1, 'state': 'running', 'owner': 'ours', 'generation': 'old',
                           'boot_id': 'old-boot', 'tool': str(Path(ctl.__file__).resolve())}
                ctl.save(node.applied, applied)
                generation = '1' * 32
                ctl.save(node.connector, {'state': 'running', 'main_netns_inode': 123, 'generation': generation,
                                          'egress': {'shared_interfaces': ['out0']}})
                journal = node.recovery / f'egress-{generation}.json'
                other = node.recovery / ('egress-' + '2' * 32 + '.json')
                ctl.save(journal, {'Bindings': ['out0']})
                ctl.save(other, {'Bindings': ['different']})
                history = node.directory / 'history/old'
                rename, save = Path.rename, ctl.save

                def interrupted_rename(source, target):
                    result = rename(source, target)
                    if (boundary == 'directory' and target == history or
                            boundary == 'connector' and source == node.connector or
                            boundary == 'gateway' and source == journal):
                        raise SystemExit('injected death after rename')
                    return result

                def interrupted_save(path, data):
                    if boundary == 'current-record' and path == node.applied and data['state'] == 'cleaned':
                        raise SystemExit('injected death before final save')
                    return save(path, data)

                with patch.object(node, 'installed', return_value={'owner': 'ours'}), \
                     patch.object(node, 'owned_container', return_value=None), patch.object(node, 'consumers_gone'):
                    with patch.object(Path, 'rename', interrupted_rename), patch.object(ctl, 'save', interrupted_save):
                        with self.assertRaises(SystemExit):
                            node.recover()
                    self.assertEqual(ctl.json_file(node.applied)['state'], 'running')
                    node.recover()
                    node.recover()
                self.assertEqual(ctl.json_file(node.applied)['state'], 'cleaned')
                self.assertEqual(ctl.json_file(history / 'connector.json')['main_netns_inode'], 123)
                self.assertFalse(node.connector.exists())
                self.assertFalse(journal.exists())
                archived = history / journal.name
                self.assertEqual(ctl.json_file(archived), {'Bindings': ['out0']})
                self.assertEqual(ctl.json_file(history / 'egress-sha256.json'), ctl.hash_bytes(archived.read_bytes()))
                self.assertEqual(ctl.json_file(other), {'Bindings': ['different']})

    def test_reboot_archives_local_pair_in_its_original_generation(self):
        for index, suffix in enumerate(('egress-link', 'nested/hosting', 'nested/hosting/',
                                        'nested//hosting', 'nested/./hosting', 'nested/with space')):
            with self.subTest(suffix=suffix):
                node = ctl.Instance('pair' + str(index))
                node.directory.mkdir()
                applied = dict(schema=1, state='running', owner='ours', generation='old',
                               boot_id='old-boot', tool=str(Path(ctl.__file__).resolve()))
                ctl.save(node.applied, applied)
                link = dict(state_dir='/run/node-infra/recovery/' + suffix, gateway_netns='egress',
                            name='local', transit='egress-tx', gateway='egress-rx')
                gen = '3' * 32
                ctl.save(node.connector, dict(generation=gen, main_netns_inode=123,
                         namespaces=[dict(name='egress', device=4, inode=456)],
                         egress=dict(link=link, shared_interfaces=['out0'])))
                local = node.recovery / suffix / 'state.json'
                ctl.save(local, dict(config=link, installed=True, Owner=dict(dev=4, inode=123),
                                     Gateway=dict(dev=4, inode=456)))
                other = node.recovery / 'other/state.json'
                ctl.save(other, {'name': 'unrelated'})
                journal = node.recovery / ('egress-' + gen + '.json')
                ctl.save(journal, {'Bindings': ['out0']})
                history = node.directory / 'history/old'
                rename = Path.rename

                def interrupt(source, target):
                    result = rename(source, target)
                    if source == local:
                        raise SystemExit('after pair state rename')
                    return result

                with patch.object(node, 'installed', return_value={'owner': 'ours'}), \
                     patch.object(node, 'owned_container', return_value=None), patch.object(node, 'consumers_gone'), \
                     patch.object(ctl, 'run') as command:
                    with patch.object(Path, 'rename', interrupt), self.assertRaises(SystemExit):
                        node.recover()
                    self.assertEqual(ctl.json_file(node.applied)['state'], 'running')
                    # Even an identical copy is not the same file on a retry.
                    archived = history / 'egress-pair.json'
                    original = history / 'kept'
                    archived.rename(original)
                    archived.write_bytes(original.read_bytes())
                    with self.assertRaisesRegex(ValueError, 'pair identity differs'):
                        node.recover()
                    self.assertEqual(ctl.json_file(node.applied)['state'], 'running')
                    original.replace(archived)
                    node.recover()
                    node.recover()
                    command.assert_not_called()
                self.assertEqual(ctl.json_file(node.applied)['state'], 'cleaned')
                self.assertFalse(local.exists())
                self.assertFalse(journal.exists())
                self.assertEqual(ctl.json_file(other), {'name': 'unrelated'})
                self.assertTrue(ctl.json_file(history / 'egress-pair.json')['installed'])
                self.assertTrue((history / journal.name).exists())

    def test_reboot_rejects_foreign_local_pair(self):
        pair = self.node.recovery / 'egress-link/state.json'
        ctl.save(pair, dict(config={'name': 'another'}, installed=True))
        (self.node.recovery / 'redirect').symlink_to(pair.parent, target_is_directory=True)
        for path in ('/run/node-infra/recovery/egress-link', '/run/node-infra/recovery/../other',
                     '/run/node-infra/recovery/redirect', '/run/node-infra/recovery/a/../b', '/tmp/other'):
            with self.subTest(path=path):
                ctl.save(self.node.connector, dict(egress=dict(link=dict(state_dir=path, name='local'))))
                with self.assertRaises(ValueError):
                    self.node.archive_boot({'generation': 'old'})
                self.assertTrue(pair.is_file())
                self.assertTrue(self.node.connector.is_file())

    def test_reboot_archive_rejects_unverified_journal_path(self):
        applied = {'generation': 'old'}
        generation = 'a' * 32
        journal = self.node.recovery / f'egress-{generation}.json'
        ctl.save(self.node.connector, {'generation': '../other'})
        with self.assertRaisesRegex(ValueError, 'invalid Connector archive generation'):
            self.node.archive_boot(applied)
        ctl.save(self.node.connector, {'generation': generation})
        journal.symlink_to(self.node.connector)
        with self.assertRaisesRegex(ValueError, 'linked reboot Gateway journal'):
            self.node.archive_boot(applied)
        self.assertTrue(self.node.connector.is_file())
        self.assertTrue(journal.is_symlink())
        self.assertFalse((self.node.directory / 'history/old').exists())

    def test_reboot_archive_rejects_changed_gateway_journal(self):
        applied = {'generation': 'old'}
        generation = 'a' * 32
        journal = self.node.recovery / f'egress-{generation}.json'
        ctl.save(self.node.connector, {'generation': generation})
        ctl.save(journal, {'Bindings': ['first']})
        rename = Path.rename

        def changed(source, target):
            result = rename(source, target)
            if source == self.node.connector:
                ctl.save(journal, {'Bindings': ['changed']})
            return result

        with patch.object(Path, 'rename', changed):
            with self.assertRaisesRegex(ValueError, 'Gateway journal changed'):
                self.node.archive_boot(applied)
        self.assertTrue(journal.exists())
        self.assertFalse((self.node.directory / 'history/old' / journal.name).exists())

    def test_foreign_reboot_archive_is_never_overwritten(self):
        applied = {'state': 'running', 'owner': 'ours', 'generation': 'old', 'boot_id': 'old-boot'}
        history = self.node.directory / 'history/old'
        history.mkdir(parents=True)
        for foreign in (None, dict(applied, owner='other', error='')):
            if foreign:
                ctl.save(history / 'applied.json', foreign)
            with self.assertRaises(ValueError):
                self.node.archive_boot(applied)
        self.assertEqual(ctl.json_file(history / 'applied.json')['owner'], 'other')
        linked = self.node.directory / 'history/linked'
        linked.symlink_to(self.root / 'missing')
        with self.assertRaisesRegex(ValueError, 'linked reboot'):
            self.node.archive_boot(dict(applied, generation='linked'))
        self.assertTrue(linked.is_symlink())

    def test_helper_intent_survives_create_start_and_remove_death(self):
        for adapter, operation, boundary in product((ctl.Instance, ctl.DockerInstance),
                                                    ('prepare', 'cleanup'), ('create', 'start', 'rm')):
            with self.subTest(runtime=adapter.runtime, operation=operation, boundary=boundary):
                node = adapter('test')
                node.lock_fd = 99
                applied = {'owner': 'ours', 'generation': 'g1', 'image': 'sha256:' + '1' * 64,
                           'boot_id': ctl.boot_id()}
                containers, calls = {}, []
                identity = 'a' * 64

                def command(*args, **kwargs):
                    self.assertEqual(args[0], node.runtime)
                    calls.append(args[1])
                    saved = ctl.json_file(node.applied)['helper']
                    if args[1] == 'create':
                        self.assertEqual(kwargs['pass_fds'], (99,))
                        self.assertNotIn('id', saved)
                        containers[saved['name']] = {'Id': identity, 'Image': applied['image'], 'Config': {'Labels': {
                            ctl.LABEL: 'ours', ctl.LABEL + '.generation': 'g1', ctl.LABEL + '.operation': operation}}}
                    if args[1] == 'start':
                        self.assertEqual(args[-1], identity)
                        self.assertEqual(saved['id'], identity)
                    if args[1] == 'rm':
                        self.assertEqual(args[-1], identity)
                        containers.clear()
                    if args[1] == boundary:
                        raise SystemExit('injected helper hook death')
                    return types.SimpleNamespace(stdout='', returncode=0)

                with patch.object(node, 'inspect', side_effect=lambda kind, name: containers.get(name)), \
                     patch.object(ctl, 'run', side_effect=command):
                    with self.assertRaises(SystemExit):
                        node.run_helper(applied, operation, ['--network=ns:' + str(node.run / 'primary')])
                    if boundary != 'rm':
                        # Recovery dies after removing the helper but before clearing its intent.
                        boundary = 'rm'
                        with self.assertRaises(SystemExit):
                            node.reap_helper(ctl.json_file(node.applied))
                    self.assertEqual(ctl.json_file(node.applied)['helper']['id'], identity)
                    node.reap_helper(ctl.json_file(node.applied))
                    node.reap_helper(ctl.json_file(node.applied))
                self.assertFalse(containers)
                self.assertNotIn('helper', ctl.json_file(node.applied))
                self.assertEqual(calls.count('rm'), 1)

    def test_docker_helper_id_save_failure_retains_container(self):
        node = ctl.DockerInstance('test')
        applied = {'owner': 'ours', 'generation': 'g1', 'image': 'sha256:' + '1' * 64,
                   'helper': {'name': node.container + '-g1-prepare', 'operation': 'prepare'}}
        ctl.save(node.applied, applied)
        data = {'Id': 'a' * 64, 'Image': applied['image'], 'Config': {'Labels': {
            ctl.LABEL: 'ours', ctl.LABEL + '.generation': 'g1', ctl.LABEL + '.operation': 'prepare'}}}
        with patch.object(node, 'inspect', side_effect=[data, data, None]), patch.object(ctl, 'run') as command:
            with patch.object(ctl, 'save', side_effect=OSError('disk full')), self.assertRaises(OSError):
                node.reap_helper(ctl.json_file(node.applied))
            command.assert_not_called()
            self.assertEqual(ctl.json_file(node.applied), applied)
            node.reap_helper(ctl.json_file(node.applied))
            command.assert_called_once_with('docker', 'rm', '--force', data['Id'])
        self.assertNotIn('helper', ctl.json_file(node.applied))

    def test_foreign_helper_blocks_recovery_before_consumers_or_mounts(self):
        applied = {'state': 'preparing', 'owner': 'ours', 'generation': 'g1', 'image': 'sha256:' + '1' * 64,
                   'tool': str(Path(ctl.__file__).resolve()),
                   'helper': {'name': self.node.container + '-g1-prepare', 'operation': 'prepare'}}
        ctl.save(self.node.applied, applied)
        with patch.object(self.node, 'installed', return_value={'owner': 'ours'}), \
             patch.object(self.node, 'owned_container', return_value=None), \
             patch.object(ctl, 'inspect', return_value={'Config': {'Labels': {ctl.LABEL: 'other'}}}), \
             patch.object(self.node, 'consumers_gone') as consumers, patch.object(ctl, 'run') as command:
            with self.assertRaisesRegex(ValueError, 'foreign helper'):
                self.node.recover()
            consumers.assert_not_called()
            command.assert_not_called()
        self.assertIn('helper', ctl.json_file(self.node.applied))

    def test_retry_after_unmount_or_final_owner_removal(self):
        for owner_exists in (True, False):
            with self.subTest(owner_exists=owner_exists):
                applied = {'schema': 1, 'state': 'releasing', 'owner': 'ours', 'generation': 'old',
                           'boot_id': ctl.boot_id(), 'tool': str(Path(ctl.__file__).resolve()),
                           'mounts': {str(self.node.run / 'bpf'): {'id': 'old'}}}
                ctl.save(self.node.applied, applied)
                if owner_exists:
                    ctl.save(self.node.run / 'owner.json', {'owner': 'ours', 'generation': 'old'})
                    (self.node.run / 'bpf').mkdir()
                with patch.object(self.node, 'installed', return_value={'owner': 'ours'}), \
                     patch.object(self.node, 'owned_container', return_value=None), \
                     patch.object(self.node, 'consumers_gone'), patch.object(ctl, 'mount_at', return_value={}), \
                     patch.object(ctl, 'run') as command:
                    self.node.recover()
                    command.assert_not_called()
                self.assertEqual(ctl.json_file(self.node.applied)['state'], 'cleaned')
                self.assertFalse(self.node.run.exists())

    def test_mount_intent_survives_exit_before_identity_update(self):
        applied = {'mounts': {}}
        path = self.node.run / 'primary'
        with patch.object(ctl, 'run', side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                self.node.create_mount(applied, path, 'nsfs', 123, '--bind', '/original', path)
        saved = ctl.json_file(self.node.applied)
        self.assertEqual(saved['mount_intents'][str(path)], {'type': 'nsfs', 'inode': 123})
        self.assertEqual(saved['mounts'], {})

    def test_visible_mount_distinguishes_hidden_shared_peer_from_stack(self):
        path = self.root / 'namespace'
        path.touch()
        # The peer at ID 13 is hidden below the self-bind at ID 11. ID 12
        # is the mount reached by path lookup, independent of table order.
        table = (f'10 1 0:1 / {self.root} rw shared:1 - tmpfs tmpfs rw\n'
                 f'11 10 0:1 / {self.root} rw shared:1 - tmpfs tmpfs rw\n'
                 f'12 11 0:4 net:[100] {path} rw shared:2 - nsfs nsfs rw\n'
                 f'13 10 0:4 net:[100] {path} rw shared:2 - nsfs nsfs rw\n')

        def inspect(table, visible):
            def read(file):
                return table if file == Path('/proc/self/mountinfo') else f'mnt_id:\t{visible}\n'
            with patch.object(Path, 'read_text', read):
                return ctl.mount_at(path)

        for rows in (table, '\n'.join(reversed(table.splitlines()))):
            self.assertEqual(inspect(rows, '12')['id'], '12')
        # A real overmount has the previous mount as an ancestor, including
        # when both refer to the same nsfs inode. It must still fail closed.
        with self.assertRaisesRegex(ValueError, 'stacked mounts'):
            inspect(table + f'14 12 0:4 net:[100] {path} rw - nsfs nsfs rw\n', '14')
        # A stale entry hidden by a parent is not a mount at the current path.
        self.assertEqual(inspect(table, '11'), {})
        with self.assertRaisesRegex(ValueError, 'disappeared'):
            inspect(table, '99')
        path.unlink()
        self.assertEqual(ctl.mount_at(path), {})

    def test_version_payload_cannot_be_replaced(self):
        package = self.root / 'package'
        (package / 'bin').mkdir(parents=True)
        (package / 'templates').mkdir()
        (package / 'bin/node-infra-ctl').write_text('original')
        (package / 'templates/node-infra.container').write_text('unit')
        (package / 'release.json').write_text('{}')
        with patch.object(ctl, 'private_directory', side_effect=lambda p: p.mkdir(parents=True, exist_ok=True)):
            destination = ctl.pin_release(package, {'version': 'v1'})
            self.assertEqual(ctl.pin_release(package, {'version': 'v1'}), destination)
            (package / 'bin/node-infra-ctl').write_text('changed')
            with self.assertRaisesRegex(ValueError, 'different bytes'):
                ctl.pin_release(package, {'version': 'v1'})
        self.assertEqual((destination / 'bin/node-infra-ctl').read_text(), 'original')

    def test_docker_helper_enters_saved_primary_without_podman_network_syntax(self):
        node = ctl.DockerInstance('test')
        primary = node.run / 'primary'
        arguments, executable = node.helper_arguments(['--network=ns:' + str(primary),
                                                       '--volume', '/pins:/run/netns:rw,rshared'])
        self.assertIn('--network=none', arguments)
        self.assertIn(str(primary) + ':/run/node-infra-primary:ro', arguments)
        self.assertFalse(any(x.startswith('--network=ns:') for x in arguments))
        self.assertEqual(executable, ['/usr/bin/nsenter', '--net=/run/node-infra-primary', ctl.RUNTIME])

    def test_docker_lost_create_response_retains_intent(self):
        node = ctl.DockerInstance('test')
        applied = {'generation': 'g1', 'helper': {'name': node.container + '-g1-prepare', 'operation': 'prepare'}}
        ctl.save(node.applied, applied)
        with patch.object(node, 'inspect', return_value=None), patch.object(ctl, 'run') as command:
            with self.assertRaisesRegex(ValueError, 'outcome is unknown'):
                node.reap_helper(applied)
        command.assert_not_called()
        self.assertEqual(ctl.json_file(node.applied), applied)

    def test_docker_previous_boot_has_no_pending_daemon_request(self):
        node = ctl.DockerInstance('test')
        applied = {'boot_id': 'old-boot', 'generation': 'g1', 'helper': {
            'name': node.container + '-g1-prepare', 'operation': 'prepare'}}
        ctl.save(node.applied, applied)
        with patch.object(node, 'inspect', return_value=None), patch.object(ctl, 'boot_id', return_value='new-boot'):
            node.run.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'outcome is unknown'):
                node.reap_helper(applied)
            node.run.rmdir()
            node.reap_helper(applied)
        self.assertNotIn('helper', ctl.json_file(node.applied))

    def test_docker_empty_placeholders_have_identity_and_reject_foreign_contents(self):
        node = ctl.DockerInstance('test')
        (node.run / 'netns').mkdir(parents=True)
        (node.run / 'bpf').mkdir()
        with patch.object(ctl, 'private_directory'), patch.object(ctl, 'mount_at', return_value={}):
            initial = node.initial_handles()
            self.assertEqual(initial['netns'], [(node.run / 'netns').stat().st_dev,
                                               (node.run / 'netns').stat().st_ino])
            (node.run / 'netns/foreign').touch()
            with self.assertRaisesRegex(ValueError, 'unowned Docker handle placeholder'):
                node.initial_handles()

    def test_docker_context_override_cannot_hide_remote_daemon(self):
        node = ctl.DockerInstance('test')
        with patch.dict(ctl.os.environ, {'DOCKER_CONTEXT': 'remote', 'DOCKER_HOST': 'unix:///run/docker.sock'}), \
             patch.object(ctl, 'run', return_value=types.SimpleNamespace(stdout=json.dumps([
                 {'Endpoints': {'docker': {'Host': 'ssh://remote'}}}]))) as command:
            with self.assertRaisesRegex(ValueError, 'local Unix socket'):
                node.daemon()
        command.assert_called_once_with('docker', 'context', 'inspect')


if __name__ == '__main__':
    unittest.main()
