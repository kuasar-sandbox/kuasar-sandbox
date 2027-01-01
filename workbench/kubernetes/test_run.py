"""Contracts for the opt-in K3s node. Real cluster checks use smoke.sh."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import call, patch

spec = importlib.util.spec_from_file_location('workbench_node', Path(__file__).with_name('run.py'))
node = importlib.util.module_from_spec(spec)
spec.loader.exec_module(node)


def server(**kwargs):
    options = dict(command='server', name='test', interface=node.DUMMY, server=None, private_sysctls=False)
    return node.profile(argparse.Namespace(**{**options, **kwargs}))


class NodeTests(unittest.TestCase):
    def test_cgroup_budget_reserves_physical_excess_and_headroom(self):
        self.assertEqual(node.budgets('1000000 100000', str(22 * node.GIB), 88, 196066716),
                         (9, 20 * 1024**2, 'system-reserved=cpu=79,memory=175095196Ki'))
        for cpu, memory in [('max 100000', str(8 * node.GIB)), ('400000 100000', 'max'),
                            ('100000 100000', str(8 * node.GIB)), ('400000 100000', str(2 * node.GIB))]:
            with self.subTest(cpu=cpu, memory=memory), self.assertRaises(ValueError):
                node.budgets(cpu, memory, 88, 196066716)

    @patch.object(node, 'resources', return_value=(9, 20 * 1024**2, 'reservation'))
    def test_scheduler_cannot_expose_host_capacity(self, _):
        for cpu, memory in [('9', '20Gi'), ('9000m', '20480Mi'), ('8', '20971520Ki')]:
            node.verify_budget({'cpu': cpu, 'memory': memory})
        for cpu, memory in [('9001m', '20Gi'), ('9', '21Gi'), ('88', '196066716Ki'), ('0', '20Gi')]:
            with self.subTest(cpu=cpu, memory=memory), self.assertRaises(ValueError):
                node.verify_budget({'cpu': cpu, 'memory': memory})

    @patch.object(node, 'mounted', return_value=False)
    def test_requires_explicit_workbench_mount(self, _):
        with self.assertRaisesRegex(ValueError, '--kubernetes'):
            node.check_environment()

    @patch.object(node, 'command')
    @patch.object(node, 'mounted', return_value=False)
    @patch.object(Path, 'read_text', return_value='0')
    @patch.object(Path, 'write_text', autospec=True)
    def test_read_only_host_settings(self, write, read, mounted, command):
        with self.assertRaisesRegex(ValueError, '--private-sysctls'):
            node.private_sysctls(False, prepare=True)
        write.assert_not_called()
        command.assert_not_called()
        node.private_sysctls(True, prepare=True)
        self.assertEqual(write.call_count, 2)
        for invocation in write.call_args_list:
            self.assertEqual(invocation.args[0].parent, Path('/run'))
        self.assertTrue(all(c.args[:2] == ('mount', '--bind') for c in command.call_args_list))

    def test_disjoint_server_and_agent_configuration(self):
        config = node.configuration(server(), 'reservation')
        self.assertEqual(set(config['disable']), {'traefik', 'servicelb', 'metrics-server'})
        self.assertIn('reservation', config['kubelet-arg'])
        self.assertIn('agent-token-file', config)
        self.assertNotIn('server', config)
        with patch.object(node, 'address', return_value='172.19.0.3'):
            agent = server(command='agent', server='172.19.0.2', interface='eth0')
            with self.assertRaises(ValueError):
                server(command='agent', server='172.19.0.3', interface='eth0')
        config = node.configuration(agent, 'reservation')
        self.assertEqual(config['server'], 'https://172.19.0.2:6443')
        self.assertEqual(config['token-file'], str(node.TOKEN))
        self.assertNotIn('disable', config)
        self.assertNotIn('agent-token-file', config)
        self.assertEqual(node.service(agent), 'k3s-agent.service')

    def test_reject_invalid_addresses_names_and_foreign_symlinks(self):
        with self.assertRaises(ValueError):
            server(name='bad/name')
        with patch.object(node, 'address', return_value='10.240.1.1'), self.assertRaises(ValueError):
            server(interface='eth0')
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'k3s'
            target.symlink_to('foreign')
            with self.assertRaisesRegex(ValueError, 'foreign path'):
                node.link(Path(__file__), target)
            self.assertEqual(str(target.readlink()), 'foreign')

    def test_reject_changed_identity_before_start(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(node, 'PROFILE', Path(tmp) / 'node.json'), \
                patch.object(node, 'private_sysctls'), patch.object(node, 'resources'), patch.object(node, 'command') as cmd:
            node.PROFILE.write_text(json.dumps(server()))
            with self.assertRaisesRegex(ValueError, 'node configuration changed'):
                node.start(server(name='different'), None)
            cmd.assert_not_called()

    def test_fast_restart_waits_for_new_kubelet_lease(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(node, 'STATE', Path(tmp)):
            config = Path(tmp) / 'config.yaml'
            config.touch()
            os.utime(config, (100, 100))
            self.assertFalse(node.fresh_lease('{"spec":{}}'))
            self.assertFalse(node.fresh_lease('{"spec":{"renewTime":"1970-01-01T00:01:39.000000Z"}}'))
            self.assertTrue(node.fresh_lease('{"spec":{"renewTime":"1970-01-01T00:01:41.000000Z"}}'))

    @patch.object(node, 'command', return_value='active')
    @patch.object(node.time, 'sleep')
    def test_retry_until_deployment_is_created(self, sleep, command):
        results = [subprocess.CompletedProcess([], 1, '', 'NotFound'), subprocess.CompletedProcess([], 0, 'ok', '')]
        with patch.object(node.subprocess, 'run', side_effect=results):
            self.assertEqual(node.wait_for(server(), 'get', 'deployment/coredns'), 'ok')
        sleep.assert_called_once()
        self.assertEqual(command.call_count, 2)

    @patch.object(node, 'command')
    def test_no_unverified_digest_alias(self, command):
        tag = 'docker.io/library/traefik:v3.8.3'
        source = {'traefik': {'reference': tag, 'index': 'sha256:good'}}
        with patch.object(Path, 'read_text', return_value=json.dumps(source)):
            command.side_effect = ['', f'{tag} oci sha256:wrong']
            with self.assertRaisesRegex(ValueError, 'unexpected Traefik'):
                node.traefik(True)
            self.assertEqual(command.call_count, 2)
            pin = 'docker.io/library/traefik@sha256:good'
            command.side_effect = ['', f'{tag} oci sha256:good', '', pin]
            node.traefik(True)
            self.assertIn(call(node.K3S, 'ctr', 'images', 'tag', tag, pin), command.call_args_list)


if __name__ == '__main__':
    unittest.main()
