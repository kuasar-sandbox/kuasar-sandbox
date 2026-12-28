#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Bind an existing native amd64 node-infra OCI asset to one Pilot build."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tarfile
import tempfile

import node_infra_assets as native
import selection
import tag_sources

ROOT = Path(__file__).resolve().parents[1]
OCI = 'application/vnd.oci.image.'
PILOT = 'ghcr.io/kuasar-sandbox/piloter/pilot-ctl'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def tar_bytes(files):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w') as tf:
        for name, (data, executable) in sorted(files.items()):
            member = tarfile.TarInfo(name)
            member.mode = 0o755 if executable else 0o644
            member.size = len(data)
            tf.addfile(member, io.BytesIO(data))
    return raw.getvalue()


def operator(binary, ca, revision, version):
    files = {}

    def blob(media, data):
        digest = sha(data)
        files['blobs/sha256/' + digest] = (data, False)
        return {'mediaType': OCI + media, 'digest': 'sha256:' + digest, 'size': len(data)}

    layer = tar_bytes({'pilot-ctl': (binary, True), 'etc/ssl/certs/ca-certificates.crt': (ca, False)})
    config = {'architecture': 'amd64', 'os': 'linux',
              'config': {'Entrypoint': ['/pilot-ctl'], 'User': '65532:65532', 'Labels': {
                  'org.opencontainers.image.revision': revision, 'org.opencontainers.image.version': version,
                  'org.opencontainers.image.source': 'https://github.com/kuasar-sandbox/piloter'}},
              'rootfs': {'type': 'layers', 'diff_ids': ['sha256:' + sha(layer)]}}
    manifest = blob('manifest.v1+json', native.canonical({
        'schemaVersion': 2, 'mediaType': OCI + 'manifest.v1+json',
        'config': blob('config.v1+json', native.canonical(config)),
        'layers': [blob('layer.v1.tar+gzip', gzip.compress(layer, mtime=0))]}))
    manifest['platform'] = {'os': 'linux', 'architecture': 'amd64'}
    manifest['annotations'] = {'org.opencontainers.image.ref.name': PILOT + ':' + version,
                               'io.containerd.image.name': PILOT + ':' + version}
    files['oci-layout'] = (native.canonical({'imageLayoutVersion': '1.0.0'}), False)
    files['index.json'] = (native.canonical({'schemaVersion': 2, 'manifests': [manifest]}), False)
    return gzip.compress(tar_bytes(files), mtime=0), PILOT + '@' + manifest['digest']


def check_contract(archive, receipt):
    # Inspect only the native image built by the aggregate job. Never extract
    # members onto the host or execute code from a candidate system image.
    required = {
        'opt/node-infra/bin/node-ctl': b'maintenance status|drain|seal|resume',
        'usr/libexec/node-infra/cri': b'cri-areas.applied',
        'usr/lib/systemd/system/node-infra-cri-reload.service': b'reload-cleanup',
        'usr/lib/systemd/system/node-infra-cri.service': b'FailureAction=exit',
        'usr/lib/systemd/system/node-infra-manage.service': b'pilot-ctl manage',
        'usr/share/node-infra/image.json': b'',
    }
    found = {}
    with tarfile.open(archive, 'r:') as tf:
        # inspect_oci already validated each blob, including the rootfs diff IDs.
        def blob(desc):
            return tf.extractfile('blobs/sha256/' + desc['digest'][7:])

        manifest = json.load(blob(json.load(tf.extractfile('index.json'))['manifests'][0]))
        for layer in manifest['layers']:
            with blob(layer) as raw, tarfile.open(fileobj=raw, mode='r|gz') as fs:
                for member in fs:
                    name = member.name.removeprefix('./')
                    directory, _, base = name.rpartition('/')
                    if base.startswith('.wh.'):
                        for path in list(found):
                            if (base == '.wh..wh..opq' and path.startswith(directory + '/')) or (
                                    path == directory + '/' + base[4:] or path.startswith(directory + '/' + base[4:] + '/')):
                                del found[path]
                    if name not in required:
                        continue
                    if not member.isfile() or member.size > 256 * 1024 * 1024:
                        raise ValueError('invalid Worker contract file ' + name)
                    content = fs.extractfile(member).read()
                    if name.endswith('image.json'):
                        meta = json.loads(content)
                        for key in ('schema', 'aggregate_version', 'arch', 'source_revision', 'components'):
                            if meta[key] != receipt[key]:
                                raise ValueError('native image receipt differs at ' + key)
                    found[name] = required[name] in content
    missing = sorted(name for name in required if not found.get(name))
    if missing:
        raise ValueError('native image lacks required CRI/maintenance support: ' + ', '.join(missing))


def validate(receipt, source, temp):
    if receipt['schema'] != 1 or receipt['arch'] != 'x86_64':
        raise ValueError('expected the x86_64 native build receipt')
    for revision in [receipt['source_revision']] + [receipt['components'][u]['sha'] for u in selection.UNITS]:
        if not re.fullmatch('[a-f0-9]{40}', revision):
            raise ValueError('missing source revision')
    if source.stat().st_size != receipt['size'] or native.digest(source) != receipt['sha256']:
        raise ValueError('native archive differs from build receipt')
    archive = temp / 'node-infra.tar'
    with gzip.open(source, 'rb') as src, archive.open('xb') as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)
    build = runpy.run_path(str(ROOT / 'node-infra/image/build.py'))
    native.inspect_oci(archive, 'x86_64')
    identity = build['inspect_archive'](archive, 'amd64', receipt['aggregate_version'], receipt['source_revision'])
    if any(receipt.get(k) != v for k, v in identity.items()):
        raise ValueError('native image manifest differs from build receipt')
    check_contract(archive, receipt)
    return native.REPOSITORY + '@' + identity['manifest_digest']


def stage(args):
    receipt = json.loads(args.receipt.read_bytes())
    if Path(receipt['archive']).name != receipt['archive'] or not receipt['archive'].endswith('.oci.tar.gz'):
        raise ValueError('expected the native OCI archive beside its receipt')
    if len(args.version) > 128 or not re.fullmatch('v[0-9]+[.][0-9]+[.][0-9]+([-.][0-9A-Za-z.-]+)?', args.version):
        raise ValueError('invalid Piloter version')
    pilot = args.piloter.resolve()
    git = ['git', '-C', str(pilot)]
    def revision_of_checkout():
        flags = tag_sources.git(pilot, 'ls-files', '-v')
        if (Path(tag_sources.git(pilot, 'rev-parse', '--show-toplevel')).resolve() != pilot or
                re.search(r'^[a-zS] ', flags, re.MULTILINE) or
                tag_sources.git(pilot, 'status', '--porcelain', '--untracked-files=all')):
            raise ValueError('use a clean Pilot source checkout')
        return tag_sources.git(pilot, 'rev-parse', 'HEAD')

    revision = revision_of_checkout()
    if revision != args.revision or not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('Piloter source differs from selected commit')
    ca = args.ca.read_bytes()
    if b'BEGIN CERTIFICATE' not in ca or b'PRIVATE KEY' in ca:
        raise ValueError('expected a public CA bundle')
    if args.output.exists():
        raise ValueError('use a fresh output path')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as d:
        temp = Path(d)
        dest = temp / 'delivery'
        dest.mkdir()
        archive = dest / 'node-infra-linux-amd64.oci.tar.gz'
        shutil.copyfile(args.receipt.parent / receipt['archive'], archive)
        worker_ref = validate(receipt, archive, temp)
        env = {**os.environ, 'GOWORK': 'off', 'GOOS': 'linux', 'GOARCH': 'amd64'}
        for key in ('GH_TOKEN', 'GITHUB_TOKEN', 'CALLER_TOKEN', 'KUASAR_CI_APP_PRIVATE_KEY'):
            env.pop(key, None)
        subprocess.run(['make', 'build', 'VERSION=' + args.version], cwd=pilot, check=True, env=env)
        runpy.run_path(str(ROOT / 'node-infra/image/build.py'))['validate_elf'](pilot / 'bin/pilot-ctl', 'amd64')
        binary = (pilot / 'bin/pilot-ctl').read_bytes()
        if subprocess.check_output([pilot / 'bin/pilot-ctl', 'version'], text=True, env=env).strip() != args.version:
            raise ValueError('incorrect pilot-ctl version')
        image, ref = operator(binary, ca, revision, args.version)
        ctl = dest / 'pilot-ctl-linux-amd64.oci.tar.gz'
        ctl.write_bytes(image)
        metadata = {'schema': 1, 'platform': 'linux/amd64', 'nodeInfra': receipt,
                    'workerImage': worker_ref, 'pilotImage': ref,
                    'piloter': {'version': args.version, 'revision': revision,
                                'binarySHA256': sha(binary), 'archiveSHA256': sha(image), 'caSHA256': sha(ca)}}
        env = f'PILOT_IMAGE={ref}\nWORKER_IMAGE={worker_ref}\n'.encode()
        files = {'piloter/bin/pilot-ctl': (binary, True), 'piloter/config/images.env': (env, False),
                 'piloter/config/compatibility.json': (native.canonical(metadata) + b'\n', False)}
        targets = ['LICENSE', 'README.md', 'config', 'examples', 'docs', 'test/sandbox.py',
                   'test/websocket.py', 'test/native_builder.py', 'hack/backup.py', 'hack/quickstart.py']
        for path in subprocess.check_output(git + ['ls-files', '--', *targets], text=True).splitlines():
            if path in ('config/images.env', 'config/compatibility.json'):
                continue
            src = pilot / path
            if src.is_symlink():
                raise ValueError('unexpected symlink in deployment bundle')
            files['piloter/' + path] = (src.read_bytes(), bool(src.stat().st_mode & 0o111))
        for file in ('config/install.sh', 'config/import.sh', 'config/operator.yaml', 'config/crds.yaml',
                     'config/admission.yaml', 'hack/backup.py', 'hack/quickstart.py'):
            if 'piloter/' + file not in files:
                raise ValueError('missing ' + file)
        (dest / 'piloter-linux-amd64.tar.gz').write_bytes(gzip.compress(tar_bytes(files), mtime=0))
        (dest / 'compatibility.json').write_bytes(native.canonical(metadata) + b'\n')
        checks = ''.join(f'{native.digest(p)}  {p.name}\n' for p in sorted(dest.iterdir()))
        (dest / 'SHA256SUMS').write_text(checks)
        if revision_of_checkout() != revision:
            raise ValueError('Piloter changed during packaging')
        dest.rename(args.output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('receipt', 'piloter', 'ca', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--revision', required=True)
    stage(parser.parse_args())
