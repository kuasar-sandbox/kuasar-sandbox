# SPDX-License-Identifier: Apache-2.0
"""Exercise the optional Kubernetes candidate without Go, KVM or cluster access."""
import argparse
import copy
import gzip
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'release'))
import kubernetes as pair

SPEC = importlib.util.spec_from_file_location('acceptance', ROOT / 'test/kubernetes/acceptance.py')
lab = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lab)


def worker(root, *, omit='', whiteout='', component=None):
    """Small native-shaped OCI input with independently verifiable layers."""
    receipt = dict(schema=1, aggregate_version='local-1', source_revision='a' * 40, arch='x86_64',
                   components={u: {'sha': 'b' * 40} for u in pair.selection.UNITS})
    files = {
        'opt/node-infra/bin/node-ctl': b'maintenance status|drain|seal|resume',
        'usr/libexec/node-infra/cri': b'cri-areas.applied',
        'usr/lib/systemd/system/node-infra-cri-reload.service': b'reload-cleanup',
        'usr/lib/systemd/system/node-infra-cri.service': b'FailureAction=exit',
        'usr/lib/systemd/system/node-infra-manage.service': b'pilot-ctl manage',
        'usr/share/node-infra/image.json': json.dumps(receipt).encode(),
    }
    if omit:
        del files[omit]
    if component:
        receipt['components'][component]['sha'] = 'c' * 40
    layers = [pair.tar_bytes({name: (data, True) for name, data in files.items()})]
    if whiteout:
        layers.append(pair.tar_bytes({whiteout: (b'', False)}))
    blobs = {'oci-layout': (b'{"imageLayoutVersion":"1.0.0"}', False)}

    def blob(data, media):
        digest = pair.sha(data)
        blobs['blobs/sha256/' + digest] = (data, False)
        return dict(digest='sha256:' + digest, size=len(data), mediaType=pair.OCI + media)

    config = blob(json.dumps({
        'os': 'linux', 'architecture': 'amd64',
        'rootfs': {'type': 'layers', 'diff_ids': ['sha256:' + pair.sha(v) for v in layers]},
        'config': {'Labels': {
            'org.opencontainers.image.version': 'local-1',
            'org.opencontainers.image.revision': 'a' * 40,
            'org.opencontainers.image.source': 'https://github.com/kuasar-sandbox/kuasar-sandbox',
            'io.kuasar-sandbox.node-infra.release': 'local-1',
            'io.kuasar-sandbox.node-infra.schema': '1'}}}).encode(), 'config.v1+json')
    manifest = blob(json.dumps({
        'schemaVersion': 2, 'config': config, 'mediaType': pair.OCI + 'manifest.v1+json',
        'layers': [blob(gzip.compress(v), 'layer.v1.tar+gzip') for v in layers]
    }).encode(), 'manifest.v1+json')
    blobs['index.json'] = (json.dumps(dict(schemaVersion=2, manifests=[manifest])).encode(), False)
    archive = root / 'native.oci.tar.gz'
    archive.write_bytes(gzip.compress(pair.tar_bytes(blobs)))
    receipt.update(archive=archive.name, sha256=pair.native.digest(archive), size=archive.stat().st_size,
                   image_id=config['digest'], manifest_digest=manifest['digest'],
                   media_type=manifest['mediaType'], manifest_size=manifest['size'])
    return receipt, archive


class PairTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_reject_unqualified_images(self):
        for kw, reason in (({'omit': 'opt/node-infra/bin/node-ctl'}, 'maintenance'),
                           ({'whiteout': 'usr/libexec/.wh.node-infra'}, 'maintenance'),
                           ({'component': 'orchestrator'}, 'components')):
            with self.subTest(kw=kw), tempfile.TemporaryDirectory() as d:
                receipt, archive = worker(self.root, **kw)
                with self.assertRaisesRegex(ValueError, reason):
                    pair.validate(receipt, archive, Path(d))

    def test_reject_receipt_mismatch(self):
        receipt, archive = worker(self.root)
        for change, reason in ((dict(arch='aarch64'), 'x86_64'), (dict(sha256='0' * 64), 'archive'),
                               (dict(manifest_digest='sha256:' + 'c' * 64), 'manifest')):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as d:
                with self.assertRaisesRegex(ValueError, reason):
                    pair.validate({**receipt, **change}, archive, Path(d))

    def test_pack_and_bind_without_rebuilding_the_worker(self):
        record, archive = worker(self.root)
        pilot = self.root / 'pilot'
        args = argparse.Namespace(receipt=self.root / 'receipt.json', piloter=pilot, ca=self.root / 'ca.pem',
                                  version='v0.1.0-rc.2', output=self.root / 'candidate')
        args.receipt.write_text(json.dumps(record))
        args.ca.write_text('-----BEGIN CERTIFICATE-----\n')
        for file in ('config/install.sh', 'config/import.sh', 'config/operator.yaml', 'config/crds.yaml',
                     'config/admission.yaml', 'hack/backup.py', 'hack/quickstart.py'):
            path = pilot / file
            path.parent.mkdir(exist_ok=True, parents=True)
            path.touch()
        (pilot / '.gitignore').write_text('bin/\n')
        (pilot / 'Makefile').write_text('build:\n\tmkdir bin\n\tcp fixture bin/pilot-ctl\n')
        (pilot / 'fixture').write_bytes(b'\x7fELF\x02\x01' + bytes(12) + b'>\x00')
        git = ['git', '-C', str(pilot)]
        subprocess.run(git + ['init', '-q'], check=True)
        subprocess.run(git + ['add', '.'], check=True)
        subprocess.run(git + ['-c', 'user.name=fixture', '-c', 'user.email=t@example.invalid',
                              'commit', '--no-gpg-sign', '-qm', 'fixture'], check=True)
        args.revision = subprocess.check_output(git + ['rev-parse', 'HEAD'], text=True).strip()
        real = subprocess.check_output

        def version(cmd, **kw):
            if cmd[0] == pilot / 'bin/pilot-ctl':
                return args.version
            return real(cmd, **kw)

        with mock.patch.object(subprocess, 'check_output', side_effect=version):
            pair.stage(args)
        subprocess.run(['sha256sum', '--quiet', '-c', 'SHA256SUMS'], cwd=args.output, check=True)
        self.assertEqual((args.output / 'node-infra-linux-amd64.oci.tar.gz').read_bytes(), archive.read_bytes())
        meta = json.loads((args.output / 'compatibility.json').read_bytes())
        self.assertEqual(meta['nodeInfra'], record)
        self.assertEqual(meta['piloter']['revision'], args.revision)
        self.assertEqual(meta['workerImage'], pair.native.REPOSITORY + '@' + record['manifest_digest'])
        operator = pair.native.inspect_oci(args.output / 'pilot-ctl-linux-amd64.oci.tar.gz', 'x86_64',
                                           version=args.version, revision=args.revision)
        self.assertEqual(meta['pilotImage'], pair.PILOT + '@' + operator['manifest_digest'])
        with tarfile.open(args.output / 'piloter-linux-amd64.tar.gz') as tf:
            self.assertEqual(json.load(tf.extractfile('piloter/config/compatibility.json')), meta)
            env = tf.extractfile('piloter/config/images.env').read().decode()
            self.assertEqual(env, f"PILOT_IMAGE={meta['pilotImage']}\nWORKER_IMAGE={meta['workerImage']}\n")
        with self.assertRaisesRegex(ValueError, 'fresh output'):
            pair.stage(args)
        (pilot / 'untracked').touch()
        with self.assertRaisesRegex(ValueError, 'clean Pilot'):
            pair.stage(args)

    def test_preflight_stops_on_wrong_cluster_or_helper(self):
        suite = object.__new__(lab.Suite)
        suite.args = argparse.Namespace(context='sandbox', node_hook=self.root / 'hook', piloter=self.root,
                                       previous_image=None)
        suite.k = mock.Mock()
        with mock.patch.object(subprocess, 'check_output', return_value='other'):
            with self.assertRaisesRegex(RuntimeError, 'context'):
                suite.provision()
        suite.k.assert_not_called()
        suite.args.node_hook.touch()
        pilot = pair.PILOT + '@sha256:' + 'a' * 64
        worker_ref = pair.native.REPOSITORY + '@sha256:' + 'b' * 64
        (self.root / 'config').mkdir()
        (self.root / 'config/compatibility.json').write_text(json.dumps({
            'schema': 1, 'platform': 'linux/amd64', 'pilotImage': pilot, 'workerImage': worker_ref,
            'nodeInfra': {'manifest_digest': lab.pinned(worker_ref)}}))
        pod = {'metadata': {'labels': {'app.kubernetes.io/name': 'pilot-operator'}},
               'status': {'conditions': [{'type': 'Ready', 'status': 'True'}]},
               'spec': {'containers': [{'name': 'operator', 'image': pilot,
                        'args': ['--worker-image=' + worker_ref, '--helper-image=' + worker_ref]}]}}
        suite.get = mock.Mock(return_value={'items': [pod, pod]})
        with mock.patch.object(subprocess, 'check_output', return_value='sandbox'):
            with self.assertRaisesRegex(RuntimeError, 'helper-image'):
                suite.provision()
        suite.k.assert_not_called()


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.suite = suite = object.__new__(lab.Suite)
        suite.args = argparse.Namespace(retire_test_data=True)
        suite.names = ['test-0']
        suite.owners = {'test': 'group'}
        suite.history = []
        suite.k = mock.Mock()
        suite.record = mock.Mock()
        self.parent = {'metadata': {'uid': 'group', 'labels': lab.LAB},
                       'status': {'activeWorker': 'test-0', 'activeOperationID': 'op'}}
        self.worker = {
            'metadata': {'name': 'test-0', 'uid': 'worker', 'resourceVersion': '4',
                         'ownerReferences': [{'controller': True, 'uid': 'group'}]},
            'status': {'podRef': {'uid': 'pod'}, 'currentRevision': 'a',
                       'conditions': [{'type': 'Available', 'status': 'True'}],
                       'update': {'operationID': 'op', 'phase': 'Sealed', 'shrink': True}}}
        self.original = copy.deepcopy(self.worker)
        suite.get = lambda name: self.parent if name == 'workerset/test' else {'items': [self.worker]}

    def test_confirmation_requires_current_lab_identity(self):
        def approve():
            self.suite.action(self.original, 'Sealed', 'op', 'retire')

        for obj, key in [(self.suite.args.__dict__, 'retire_test_data'),
                         (self.parent['metadata'], 'uid'), (self.worker['metadata'], 'uid'),
                         (self.parent['status'], 'activeOperationID'), (self.parent['status'], 'activeWorker'),
                         (self.worker['metadata']['ownerReferences'][0], 'uid'),
                         (self.worker['status']['podRef'], 'uid'),
                         (self.worker['status']['update'], 'phase'),
                         (self.worker['status']['update'], 'operationID')]:
            with self.subTest(key=key), mock.patch.dict(obj, {key: None}):
                with self.assertRaises(RuntimeError):
                    approve()
        self.suite.k.assert_not_called()
        approve()
        self.suite.k.assert_called_once_with(
            'annotate', 'worker/test-0', 'pilot.kuasar-sandbox.io/action=retire:op',
            '--resource-version=4', '--overwrite')

    def test_retirement_requires_all_three_steps(self):
        self.worker['status']['update']['phase'] = 'WaitingForRetirement'
        calls = []

        def simulate(worker, phase, operation, action):
            calls.append((operation, action))
            self.worker['status']['update']['phase'] = {
                'drain': 'Drained', 'seal': 'Sealed', 'retire': 'Retired'}[action]

        self.suite.action = simulate
        self.suite.denied = mock.Mock()
        self.suite.transition(self.original, shrink=True)
        self.assertEqual(calls, [('op', 'drain'), ('op', 'seal'), ('op', 'retire')])

    def test_reject_reuse_from_any_previous_generation(self):
        status = self.worker['status']
        for index in range(3):
            for key in ('nodeUID', 'dataClaimUID', 'dataBindingUID', 'dataKeyUID', 'dataVolumeUID',
                        'dataClaimName', 'activeDataGeneration'):
                status[key] = 'node' if key == 'nodeUID' else key + str(index)
            if index == 2:
                for key in ('dataClaimUID', 'dataBindingUID', 'dataKeyUID', 'dataVolumeUID'):
                    with self.subTest(key=key), mock.patch.dict(status, {key: key + '0'}):
                        with self.assertRaisesRegex(RuntimeError, key):
                            self.suite.remember(self.worker)
            self.suite.remember(self.worker)
        self.assertEqual(len(self.suite.history), 3)


if __name__ == '__main__':
    unittest.main()
