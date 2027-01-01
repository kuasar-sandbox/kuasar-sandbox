"""Offline fixture tests for the Workbench Kubernetes image inputs."""
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('kubernetes_collect', Path(__file__).with_name('collect.py'))
collect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collect)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def airgap(path):
    parts = {'oci-layout': b'{"imageLayoutVersion":"1.0.0"}'}

    def add(data, media):
        parts['blobs/sha256/' + digest(data)] = data
        return {'size': len(data), 'digest': 'sha256:' + digest(data),
                'mediaType': 'application/vnd.oci.image.' + media}

    def image(name):
        config = add(collect.encoded({'os': 'linux', 'architecture': 'amd64'}), 'config.v1+json')
        layer = add(name.encode(), 'layer.v1.tar')
        manifest = add(collect.encoded({'config': config, 'layers': [layer]}), 'manifest.v1+json')
        manifest['platform'] = {'os': 'linux', 'architecture': 'amd64'}
        index = add(collect.encoded({'manifests': [manifest]}), 'index.v1+json')
        index['annotations'] = {'io.containerd.image.name': 'docker.io/' + name}
        return index

    parts['index.json'] = collect.encoded({'manifests': [image('keep'), image('omit')]})
    parts['manifest.json'] = collect.encoded([{'RepoTags': [name]} for name in ('keep', 'omit')])
    with tarfile.open(path, 'w') as archive:
        for name, data in parts.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))


class CollectionTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.source = self.root / 'airgap.tar'
        airgap(self.source)

    def test_airgap_closure(self):
        path = self.root / 'slim.gz'
        collect.slim(self.source, path, ['keep'])
        with tarfile.open(path) as archive:
            names = archive.getnames()
            self.assertIn('blobs/sha256/' + digest(b'keep'), names)
            self.assertNotIn('blobs/sha256/' + digest(b'omit'), names)
            self.assertEqual(len(names), 7)  # layout, two catalogs, index, manifest, config, layer
            self.assertEqual(json.load(archive.extractfile('manifest.json')), [{'RepoTags': ['keep']}])
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            collect.slim(self.source, self.root / 'missing.gz', ['missing'])

    def test_offline_stage_and_verify_against_source_lock(self):
        selected = self.root / 'selected.gz'
        collect.slim(self.source, selected, ['keep'])
        cache = self.root / 'cache'
        cache.mkdir()
        for data in (self.source.read_bytes(), b'k3s', b'gateway'):
            (cache / digest(data)).write_bytes(data)
        lock = self.root / 'sources.json'
        lock.write_text(json.dumps({
            'files': {'k3s': {'sha256': digest(b'k3s')}},
            'airgap': {'images': ['keep'], 'sha256': digest(self.source.read_bytes()),
                       'selected_tar_sha256': digest(gzip.decompress(selected.read_bytes()))},
            'traefik': {'archive_sha256': digest(b'gateway')},
        }))
        output = self.root / 'out'
        with patch.object(collect, 'LOCK', lock), patch.object(collect.subprocess, 'run') as run:
            collect.collect(output, cache, offline=True)
            run.assert_not_called()
            self.assertEqual((output / 'k3s').stat().st_mode & 0o777, 0o555)
            self.assertEqual((output / collect.AIRGAP).read_bytes(), selected.read_bytes())
            with self.assertRaisesRegex(ValueError, 'new or empty'):
                collect.collect(output, cache)
            (output / lock.name).unlink()
            (output / lock.name).write_text('{}')
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                collect.verify(output)

    def test_traefik_rejects_drift_before_copy(self):
        asset = json.loads(collect.LOCK.read_bytes())['traefik']
        index = collect.encoded({'manifests': [{'platform': {'architecture': 'amd64', 'os': 'linux'},
                                                'digest': 'sha256:' + 'b' * 64}]})
        target = self.root / 'bad.tar'
        with patch.object(collect.subprocess, 'check_output', return_value=index), \
                patch.object(collect.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'index mismatch'):
                collect.traefik(asset, target)
            with self.assertRaisesRegex(ValueError, 'manifest mismatch'):
                collect.traefik({**asset, 'index': 'sha256:' + digest(index)}, target)
            run.assert_not_called()
            self.assertFalse(target.exists())

    def test_bad_and_missing_cache_never_publish(self):
        output = self.root / 'out'
        cache = self.root / 'cache'
        with patch.object(collect.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'offline'):
                collect.collect(output, cache, offline=True)
            first = next(iter(json.loads(collect.LOCK.read_bytes())['files'].values()))
            (cache / first['sha256']).write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                collect.collect(output, cache)
            run.assert_not_called()
            self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
