#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise the native CRI hooks without privileges or a live API server."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import ModuleType
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[2] / 'node-infra/image/rootfs/usr/libexec/node-infra/cri'
cri = ModuleType('cri')
exec(compile(SCRIPT.read_bytes(), str(SCRIPT), 'exec'), cri.__dict__)


class CRITest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.home = Path(root.name)
        self.data = self.home / 'data'
        self.data.mkdir()
        self.identity = self.data / '.pilot-identity'
        self.calls = mock.Mock()
        subst = mock.patch.multiple(cri, DATA=self.data, RUN=self.home, GATEWAY=self.home, run=self.calls,
                                    OWNER=self.home / 'owner', AREA_FILE=self.home / 'areas.json',
                                    CONFIG=self.home / 'gateway.yaml')
        subst.start()
        self.addCleanup(subst.stop)
        env = {k: 'value' for k in cri.ENVIRONMENT}
        env.update(PILOT_ORDINAL='0', POD_IP='10.0.0.1')
        source = mock.patch.dict(os.environ, env)
        source.start()
        self.addCleanup(source.stop)
        cri.AREA_FILE.write_text('{"areas": []}')

    def test_volume_lock_and_fencing(self):
        with self.assertRaises(BlockingIOError):
            fd = os.open(self.data, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                cri.prepare()
            finally:
                os.close(fd)
        self.calls.assert_not_called()
        self.calls.side_effect = subprocess.CalledProcessError(1, 'authorize')
        with self.assertRaises(subprocess.CalledProcessError):
            cri.prepare()
        self.assertFalse(self.identity.exists())
        self.calls.side_effect = None
        cri.prepare()
        self.assertEqual(json.loads(self.identity.read_text()), {k: os.environ[k] for k in cri.IDENTITY})
        self.assertEqual(self.calls.call_args.args[0], 'systemd-notify')
        with self.assertRaisesRegex(ValueError, 'replayed'):
            cri.prepare()
        os.environ['PILOT_POD_UID'] = 'replacement'
        for k in cri.IDENTITY[:2]:
            with mock.patch.dict(os.environ, {k: '9'}), self.assertRaisesRegex(ValueError, 'different Worker'):
                cri.prepare()
        cri.prepare()
        self.assertEqual(json.loads(self.identity.read_text())['PILOT_POD_UID'], 'replacement')

    def test_refuse_unclaimed_data(self):
        (self.data / 'sandbox').mkdir()
        with self.assertRaisesRegex(ValueError, 'non-empty'):
            cri.prepare()
        self.calls.assert_not_called()

    def test_uplink_by_address_and_no_external_pool(self):
        addr = [{'flags': ['UP'], 'ifname': 'net2', 'addr_info': [{'local': os.environ['POD_IP']}]}]
        with mock.patch.object(cri, 'output', return_value=json.dumps(addr)):
            self.assertEqual(cri.uplink(), 'net2')
        with mock.patch.object(cri, 'output', return_value=json.dumps(addr * 2)):
            with self.assertRaisesRegex(ValueError, 'unique active'):
                cri.uplink()
        with self.assertRaisesRegex(ValueError, 'managed'):
            cri.render([{'pools': [{'interface': 'eth0'}]}], 'net2')

    def test_reload_requires_native_confirmation(self):
        cri.OWNER.touch()
        cri.CONFIG.write_text('{}')
        cri.AREA_FILE.write_text('{"areas":[{"vni":1,"pools":[{"name":"p"}]}]}')
        with mock.patch.object(cri, 'uplink', return_value='net2'), mock.patch.object(
                cri, 'status', side_effect=[(3, 2, None), (3, 3, None)]):
            cri.reload_areas()
        self.calls.assert_any_call('systemctl', 'reload', 'connector-egress.service')
        area = self.home / json.loads(cri.CONFIG.read_text())['area_files'][0]
        self.assertEqual(json.loads(area.read_text())['pools'][0]['interface'], 'net2')
        self.calls.reset_mock()
        cri.AREA_FILE.write_text('{"areas":[{"vni":1,"routes":[]}]}')
        with mock.patch.object(cri, 'uplink', return_value='net2'), mock.patch.object(
                cri, 'status', side_effect=[(3, 3, None), (7, 4, None)]):
            with self.assertRaisesRegex(ValueError, 'restarted'):
                cri.reload_areas()
        self.calls.assert_called_with('systemctl', 'stop', 'connector-egress.service')
        self.assertTrue((self.home / 'cri-egress.closed').exists())
        with mock.patch.object(cri, 'uplink', return_value='net2'), mock.patch.object(
                cri, 'status', side_effect=[FileNotFoundError(), (8, 1, None)]):
            cri.reload_areas()
        self.calls.assert_any_call('systemctl', 'start', 'connector-egress.service')
        self.assertFalse((self.home / 'cri-egress.closed').exists())

    def test_matching_files_do_not_prove_reload(self):
        config = {'area_files': ['cri-a.yaml']}
        cri.publish(cri.CONFIG, config)
        with mock.patch.object(cri, 'status', side_effect=[(8, 2, None), (8, 3, None)]):
            cri.apply(config)
        self.calls.assert_called_once_with('systemctl', 'reload', 'connector-egress.service')
        self.calls.reset_mock()
        with mock.patch.object(cri, 'status', return_value=(8, 3, None)):
            cri.apply(config)
        self.calls.assert_not_called()
        with mock.patch.object(cri, 'status', side_effect=[(9, 3, None), (9, 4, None)]):
            cri.apply(config)
        self.calls.assert_called_once_with('systemctl', 'reload', 'connector-egress.service')

    def test_interrupted_and_failed_transactions(self):
        config = {'area_files': []}
        cri.publish(cri.CONFIG, {})
        self.calls.side_effect = KeyboardInterrupt()
        with mock.patch.object(cri, 'status', return_value=(8, 2, None)), self.assertRaises(KeyboardInterrupt):
            cri.apply(config)
        self.assertTrue((self.home / 'cri-egress.pending').exists())
        self.calls.side_effect = None
        self.calls.reset_mock()
        with mock.patch.object(cri, 'status', return_value=(9, 1, None)):
            cri.apply(config)
        self.assertEqual(self.calls.call_args_list, [
            mock.call('systemctl', op, 'connector-egress.service') for op in ['stop', 'start']])
        self.assertFalse((self.home / 'cri-egress.pending').exists())
        self.calls.reset_mock()
        with mock.patch.dict(os.environ, SERVICE_RESULT='success'):
            cri.cleanup_reload()
        self.calls.assert_not_called()
        with mock.patch.dict(os.environ, SERVICE_RESULT='timeout'):
            cri.cleanup_reload()
        self.calls.assert_called_once_with('systemctl', 'stop', 'connector-egress.service')
        self.assertTrue((self.home / 'cri-egress.closed').exists())

    def test_fail_closed_on_stale_generation_and_wrong_projection(self):
        cri.OWNER.touch()
        cri.CONFIG.write_text('{}')
        cri.AREA_FILE.write_text('{"areas":[{"vni":1}]}')
        with mock.patch.object(cri, 'uplink', return_value='net2'), mock.patch.object(
                cri, 'status', return_value=(8, 3, None)), mock.patch.object(
                cri.time, 'monotonic', side_effect=[0, 5]), self.assertRaisesRegex(ValueError, 'not confirm'):
            cri.reload_areas()
        self.calls.assert_any_call('systemctl', 'stop', 'connector-egress.service')
        (self.home / 'cri-egress.closed').unlink()
        cri.publish(self.home / 'cri-areas.applied', 'unrelated')
        with self.assertRaisesRegex(ValueError, 'revision not confirmed'):
            cri.reload_request()
        self.calls.assert_called_with('systemctl', 'start', 'node-infra-cri-reload.service')

    def test_prepare_failure_exits_container(self):
        unit = SCRIPT.parents[2] / 'lib/systemd/system/node-infra-cri.service'
        self.assertIn('FailureAction=exit\nFailureActionExitStatus=78', unit.read_text())
        with mock.patch.object(cri.subprocess, 'run', return_value=mock.Mock(stdout='usage: node-ctl')):
            with self.assertRaisesRegex(ValueError, 'maintenance protocol'):
                cri.enable()


if __name__ == '__main__':
    unittest.main()
