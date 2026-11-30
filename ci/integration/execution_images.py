"""Bind product execution to published Workbench versions or exact staged bytes."""
import contextlib
import fcntl
import hashlib
import json
import os
import stat
from pathlib import Path
import re
import subprocess

import artifacts

STAGED = 'staged-workbench-v1'
QUALIFICATION = 'native-offline-and-product-v1'
REGISTRY = 'ghcr.io/kuasar-sandbox/workbench'


def validate(plan, arch, image):
    require = artifacts.require
    if set(image) == {'reference'}:
        require(re.fullmatch(re.escape(REGISTRY) + r':v[0-9]+\.[0-9]+\.[0-9]+(?:-preview\.[0-9]{8}(?:\.[1-9][0-9]*)?)?', image['reference']),
                'invalid executor version tag')
        return
    require(set(image) == {'kind', 'reference', 'image_id', 'archive', 'sha256', 'size', 'artifact',
                           'aggregate_version', 'source_revision'}, 'unexpected staged executor fields')
    require(image['kind'] == STAGED and plan['mode'] == 'exact-assets' and plan['baseline'].get('staged'),
            'staged executor requires exact aggregate assets')
    version, revision = plan['baseline']['version'], plan['baseline']['sha']
    archive = f'workbench-{arch}-{version.removeprefix("release-")}.tar.gz'
    assets = [row for row in plan['baseline']['assets'] if row['name'] == archive]
    require(len(assets) == 1 and image['archive'] == archive and
            image['sha256'] == assets[0]['digest'].removeprefix('sha256:') and
            type(image['size']) is int and image['size'] == assets[0]['size'] and
            image['aggregate_version'] == version and image['source_revision'] == revision,
            'staged executor differs from selected aggregate bytes')
    require(re.fullmatch('sha256:[0-9a-f]{64}', image['image_id']) and
            image['reference'] == 'archive:sha256:' + image['sha256'] and
            image['artifact'] == f"workbench-image-{arch}-{plan['execution_run']['run_id']}",
            'staged executor image or producer identity differs')


def from_stage(plan, stage):
    require = artifacts.require
    require(plan['mode'] == 'exact-assets' and plan['baseline'].get('staged'),
            'only an admitted aggregate can select its staged Workbench')
    images = {}
    for arch in artifacts.ARCHES:
        receipt_path = Path(stage) / 'workbench' / f'workbench-{arch}.json'
        require(receipt_path.is_file() and not receipt_path.is_symlink() and receipt_path.stat().st_size < 65536,
                'missing bounded staged Workbench receipt')
        receipt = json.loads(receipt_path.read_text())
        image = {key: receipt[key] for key in ('image_id', 'archive', 'sha256', 'size',
                                              'aggregate_version', 'source_revision')}
        require(receipt['arch'] == arch, 'staged Workbench receipt has another architecture')
        image.update(kind=STAGED, reference='archive:sha256:' + image['sha256'],
                     artifact=f"workbench-image-{arch}-{plan['execution_run']['run_id']}")
        validate(plan, arch, image)
        images[arch] = image
    return images


# Shared across runner users on this Linux host; the Docker daemon ID also
# separates contexts/endpoints. A lock is coordination only, never image proof.
LOCK_ROOT = Path('/tmp')


@contextlib.contextmanager
def import_lock(daemon, image_id):
    key = hashlib.sha256((daemon + '\0' + image_id).encode()).hexdigest()
    path = LOCK_ROOT / ('kuasar-workbench-import-' + key + '.lock')
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        # Opening an existing file without O_CREAT also supports Linux's
        # protected_regular policy when different runner users share /tmp.
        mask = os.umask(0)
        try:
            try:
                fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o666)
            except FileExistsError:
                fd = os.open(path, flags)
        finally:
            os.umask(mask)
    with os.fdopen(fd, 'r+') as lock:
        info = os.fstat(lock.fileno())
        artifacts.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                          'invalid Workbench import lock')
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def image_present(image_id):
    result = subprocess.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', image_id],
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        return False
    artifacts.require(result.stdout.strip() == image_id, 'Docker returned another Workbench image ID')
    return True


def load_staged(plan, arch, image, directory):
    validate(plan, arch, image)
    artifacts.require(image.get('kind') == STAGED and directory is not None,
                      'missing selected staged Workbench transport')
    archive = Path(directory) / image['archive']
    artifacts.require(archive.is_file() and not archive.is_symlink() and
                      archive.stat().st_size == image['size'] and artifacts.digest(archive) == image['sha256'],
                      'staged Workbench transport bytes differ from the immutable plan')
    image_id = image['image_id']
    if image_present(image_id):
        return image_id
    daemon = subprocess.run(['docker', 'info', '--format', '{{.ID}}'], check=True,
                            capture_output=True, text=True, timeout=30).stdout.strip()
    artifacts.require(daemon and len(daemon) < 256, 'missing Docker daemon identity')
    with import_lock(daemon, image_id):
        if not image_present(image_id):
            subprocess.run(['docker', 'load', '-i', str(archive)], check=True, timeout=900)
            artifacts.require(image_present(image_id), 'Workbench archive did not import its selected image')
    # The caller still checks native architecture and source/version labels,
    # then starts its own isolated container and private output directories.
    return image_id
