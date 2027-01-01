#!/usr/bin/env python3
"""Collect and validate pinned linux/amd64 inputs for Workbench Kubernetes tests."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

LOCK = Path(__file__).with_name('sources.json')
AIRGAP = 'k3s-airgap-images-amd64.tar.gz'
TRAEFIK = 'traefik-index.oci.tar'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check(path, expected, compressed=False):
    require(path.is_file() and not path.is_symlink(), f'missing or unsafe asset: {path}')
    # The gzip stream may differ across zlib versions. Pin its complete tar payload.
    with (gzip.open if compressed else open)(path, 'rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    require(actual == expected, f'SHA-256 mismatch: {path}')


def verify(directory):
    """Verify the staged payload against the checkout, never a supplied lock."""
    root = Path(directory)
    require(root.is_dir() and not root.is_symlink(), 'invalid Kubernetes input directory')
    sources = json.loads(LOCK.read_bytes())
    check(root / LOCK.name, hashlib.sha256(LOCK.read_bytes()).hexdigest())
    for name, asset in sources['files'].items():
        check(root / name, asset['sha256'])
    check(root / AIRGAP, sources['airgap']['selected_tar_sha256'], compressed=True)
    check(root / TRAEFIK, sources['traefik']['archive_sha256'])


def encoded(value):
    return json.dumps(value, separators=(',', ':')).encode()


def amd64(index):
    entries = [item for item in index['manifests'] if item.get('platform', {}).get('os') == 'linux'
               and item['platform'].get('architecture') == 'amd64']
    require(len(entries) == 1, 'expected one linux/amd64 manifest')
    return entries[0]


def blob(descriptor, data):
    digest = hashlib.sha256(data).hexdigest()
    require(descriptor['digest'] == 'sha256:' + digest and descriptor['size'] == len(data),
            'OCI descriptor mismatch')
    return 'blobs/sha256/' + digest


def slim(source, target, images):
    """Keep the named images, their OCI descriptor closure and Docker metadata."""
    with tarfile.open(source, 'r:') as archive:
        def read(name):
            return archive.extractfile(name).read()

        def name(entry):
            return entry['annotations']['io.containerd.image.name'].removeprefix('docker.io/')

        def visit(descriptor):
            data = read('blobs/' + descriptor['digest'].replace(':', '/'))
            selected.add(blob(descriptor, data))
            if 'index' in descriptor['mediaType'] or 'manifest.list' in descriptor['mediaType']:
                visit(amd64(json.loads(data)))
            elif 'manifest' in descriptor['mediaType']:
                document = json.loads(data)
                visit(document['config'])
                for layer in document['layers']:
                    visit(layer)

        index = json.loads(read('index.json'))
        entries = [item for item in index['manifests'] if name(item) in images]
        docker = [item for item in json.loads(read('manifest.json')) if item['RepoTags'][0] in images]
        require(sorted(map(name, entries)) == sorted(images) == sorted(item['RepoTags'][0] for item in docker),
                'incomplete K3s airgap image set')
        selected = set()
        for entry in entries:
            visit(entry)
        index['manifests'] = entries
        replacements = {'index.json': encoded(index), 'manifest.json': encoded(docker)}
        with target.open('xb') as raw, gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0,
                compresslevel=6) as stream, tarfile.open(fileobj=stream, mode='w') as output:
            for item in archive:
                if item.name in replacements:
                    data = replacements[item.name]
                    item.size = len(data)
                    output.addfile(item, io.BytesIO(data))
                elif item.name in selected or item.name == 'oci-layout' or item.isdir():
                    output.addfile(item, archive.extractfile(item) if item.isfile() else None)


def traefik(asset, target):
    """Preserve the original index digest for the pinned Gateway workload."""
    repository, tag = asset['reference'].rsplit(':', 1)
    with tempfile.TemporaryDirectory() as directory:
        auth = Path(directory) / 'auth.json'
        auth.write_text('{"auths":{}}')
        env = {**os.environ, 'REGISTRY_AUTH_FILE': str(auth)}
        index = subprocess.check_output(['skopeo', 'inspect', '--raw', f'docker://{repository}@{asset["index"]}'],
                                        env=env, timeout=180)
        require('sha256:' + hashlib.sha256(index).hexdigest() == asset['index'], 'Traefik index mismatch')
        descriptor = amd64(json.loads(index))
        require(descriptor['digest'] == asset['manifest'], 'Traefik manifest mismatch')
        image = Path(directory) / 'image'
        subprocess.run(['skopeo', 'copy', '--preserve-digests', '--retry-times', '2',
                        f'docker://{repository}@{asset["manifest"]}', f'dir:{image}'],
                       env=env, timeout=900, check=True)
        manifest = (image / 'manifest.json').read_bytes()
        parts = {blob(descriptor, manifest): manifest, 'blobs/' + asset['index'].replace(':', '/'): index}
        document = json.loads(manifest)
        for entry in [document['config'], *document['layers']]:
            data = (image / entry['digest'].removeprefix('sha256:')).read_bytes()
            parts[blob(entry, data)] = data
        root = {'mediaType': json.loads(index)['mediaType'], 'size': len(index), 'digest': asset['index'],
                'annotations': {'io.containerd.image.name': asset['reference'], 'org.opencontainers.image.ref.name': tag}}
        parts['index.json'] = encoded({'schemaVersion': 2, 'manifests': [root]})
        parts['oci-layout'] = encoded({'imageLayoutVersion': '1.0.0'})
        with tarfile.open(target, 'x') as output:
            for name, data in sorted(parts.items()):
                item = tarfile.TarInfo(name)
                item.size = len(data)
                output.addfile(item, io.BytesIO(data))


def fetch(asset, cache, offline):
    digest = asset.get('sha256') or asset['archive_sha256']
    path = cache / digest
    if not path.exists() and not path.is_symlink():
        require(not offline, f'offline Kubernetes asset missing: {digest}')
        with tempfile.TemporaryDirectory(dir=cache) as directory:
            target = Path(directory) / digest
            if 'url' in asset:
                subprocess.run(['curl', '--proto', '=https', '-fsSL', '--retry', '2', '--max-time', '600',
                                '--output', str(target), asset['url']], check=True, timeout=1900)
            else:
                traefik(asset, target)
            check(target, digest)
            target.replace(path)
    check(path, digest)
    return path


def stage(source, output):
    """Recheck transported bytes and copy only the pinned runtime inputs."""
    import modules
    verify(source)
    names = [LOCK.name, AIRGAP, TRAEFIK, *json.loads(LOCK.read_bytes())['files']]
    for name in names:
        shutil.copyfile(source / name, output / name)
        (output / name).chmod(0o555 if name == 'k3s' else 0o444)
    verify(output)
    modules.stage(output / 'go.sum', output / 'goproxy', source / 'goproxy', offline=True)
    for name in ('run.py', 'smoke.sh', 'piloter.sh'):
        shutil.copyfile(LOCK.with_name(name), output / name)
        (output / name).chmod(0o555)


def collect(output, cache=None, offline=False):
    output = Path(output)
    require(not output.is_symlink() and (not output.exists() or output.is_dir() and not any(output.iterdir())),
            'expected a new or empty Kubernetes output directory')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        cache = Path(cache) if cache else Path(directory) / 'cache'
        require(not cache.is_symlink() and not cache.resolve().is_relative_to(output.resolve()),
                'Kubernetes cache must be separate from the output')
        cache.mkdir(parents=True, exist_ok=True)
        stage = Path(directory) / 'payload'
        stage.mkdir()
        shutil.copyfile(LOCK, stage / LOCK.name)
        sources = json.loads(LOCK.read_bytes())
        for name, asset in sources['files'].items():
            shutil.copyfile(fetch(asset, cache, offline), stage / name)
        slim(fetch(sources['airgap'], cache, offline), stage / AIRGAP, sources['airgap']['images'])
        shutil.copyfile(fetch(sources['traefik'], cache, offline), stage / TRAEFIK)
        verify(stage)
        for path in stage.iterdir():
            path.chmod(0o555 if path.name == 'k3s' else 0o444)
        if 'go.sum' in sources['files']:
            import modules
            modules.stage(stage / 'go.sum', stage / 'goproxy', cache / 'goproxy', offline)
        stage.chmod(0o755)
        stage.replace(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--cache', type=Path, help='optional directory keyed by SHA-256')
    parser.add_argument('--offline', action='store_true', help='require all inputs in the local cache')
    parser.add_argument('--stage-from', type=Path, help='stage already collected files into a build context')
    args = parser.parse_args()
    if args.stage_from:
        stage(args.stage_from, args.output)
    else:
        collect(args.output, args.cache, args.offline)
