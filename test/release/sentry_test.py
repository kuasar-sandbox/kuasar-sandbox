"""Run the native installation guide against small, independently pinned archives."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'release'))
import selection
import sentry
import preview_coordinator as preview

TAG = 'sentry-v1.2.3'
ARCHIVE = 'gvisor-sentry-x86_64-v1.2.3.tar.gz'
BUILD = 'kuasar-v1-' + 'a'*64
PIN = 'sentry_tag: ' + TAG + '\nsentry_sha256: ' + 'a'*64 + '\n'


def manifest(daily=False):
    result = 'version: release-v1.0.0\ndelivery: node-infra-v2\n'
    if daily:
        result += 'preview_version: preview.20270101\n'
    return result + 'components:\n' + ''.join(
        '  ' + unit + ': ' + (unit + '-' if unit in ('runtime', 'vmlinux') else '') + 'v1.0.0\n'
        for unit in selection.UNITS)


def blocks(language=''):
    text = (ROOT / ('docs/installation' + language + '.md')).read_text()
    return re.findall(r'(?ms)^' + chr(96)*3 + 'bash\n(.*?)^' + chr(96)*3, text)


class Selection(unittest.TestCase):
    def test_sentry_pin_is_optional_atomic_and_separate_from_component_set(self):
        for daily in (True, False):
            source = manifest(daily)
            expected = selection.parse_manifest(source, 'plain', daily)
            self.assertEqual(selection.parse_manifest(source + PIN, 'selected', daily), expected)
            self.assertEqual(selection.sentry(selection.read_simple_yaml(source + PIN, 'pin'), 'pin'),
                             (TAG, 'a'*64))
            for invalid in [*PIN.splitlines(), PIN[:-3], PIN.replace(TAG, TAG+'-preview.20270101'),
                            PIN.replace(TAG, 'v0.1.0'), PIN.replace(TAG, 'sentry-v1.0.0-rc.1')]:
                with self.subTest(invalid=invalid), self.assertRaises(selection.ManifestError):
                    selection.parse_manifest(source + invalid, 'invalid', daily)

    def test_preview_preserves_explicit_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'releases').mkdir()
            path = root / 'releases/daily-preview.yaml'
            content = manifest(True)
            path.write_text(content + PIN)
            remote = {'content': base64.b64encode(path.read_bytes()).decode()}
            with (patch.object(preview, 'branch_sha', return_value='a'*40),
                  patch.object(preview, 'api', return_value=remote),
                  patch.object(preview.prepare_notes, 'prepare', side_effect=lambda current, generated, *a, **kw: generated)):
                self.assertEqual(preview.persist_manifest(content, 'release-v1.0.0-preview.20270101',
                                                          root=root, source_sha='a'*40), 'a'*40)

    def test_guides_share_exact_installer(self):
        self.assertEqual(blocks(), blocks('_zh'))
        self.assertEqual(len(blocks()), 3)


@unittest.skipUnless(platform.machine() == 'x86_64', 'native Sentry installation')
class Installer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.download = self.root / 'input'
        self.download.mkdir()
        self.files = {'bin/'+name: (name.encode(), 0o755) for name in sentry.FILES}
        self.record = dict(tag=TAG, protocol='kuasar-launch/1', build=BUILD, platform='linux/amd64',
                           module=[sentry.MODULE, 'v0.1.0', 'h1:'+'B'*43+'='], go='go1.27.5',
                           assets={name: hashlib.sha256(name.encode()).hexdigest() for name in sentry.FILES})

    def archive(self, name, files):
        path = self.download / name
        with tarfile.open(path, 'w:gz') as output:
            for member, (data, mode) in files.items():
                info = tarfile.TarInfo('./' + member)
                info.size = len(data)
                info.mode = mode
                output.addfile(info, io.BytesIO(data))
        return path

    def install(self, name, *, enabled=True, build=BUILD, init=b'disk_slot_v1', error=False):
        dest = self.root / name
        archive = self.archive(ARCHIVE, {**self.files, 'share/sentry.json': (json.dumps(self.record).encode(), 0o644)})
        cli = ('#!/bin/sh\ntest "$*" = "gvisor --check" || exit 17\necho kuasar-launch/1 ' + build + '\n').encode()
        platform_archive = self.archive('platform-fixture.tar.gz', {
            'guide/check-sentry.py': ((ROOT / 'release/sentry.py').read_bytes(), 0o644),
            'guide/sentry.tsv': ((TAG + '\t' + sentry.digest(archive) + '\n').encode(), 0o644),
            'test/demo/demo_common.sh': (b'', 0o755), 'test/demo/requirements.txt': (b'', 0o644),
            'bin/sandbox-init': (init, 0o755), 'bin/sandbox-ctl': (cli, 0o755),
            'bin/sandbox-runtime.bundle': (b'fixture', 0o644)})
        archives = [platform_archive, archive] if enabled else [platform_archive]
        (self.download/'files.tsv').write_text(''.join(
            f'{a.name}\t{a.stat().st_size}\tsha256:{sentry.digest(a)}\n' for a in archives))
        env = dict(os.environ, DOWNLOAD_DIR=str(self.download), INSTALL_DIR=str(dest),
                   DOWNLOAD_WORKBENCH='0', DOWNLOAD_SENTRY='1' if enabled else '0')
        result = subprocess.run(['bash', '-c', blocks()[1]], cwd=self.root, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, not error, result.stderr)
        self.assertEqual(dest.exists(), not error)
        self.assertFalse(list(self.root.glob('.kuasar-install.*')))
        return dest

    def test_install_reject_mixed_upgrade_retry_previous_and_kvm_only(self):
        old = self.install('original')
        self.install('mismatch', build='kuasar-v1-'+'b'*64, error=True)
        self.install('stale', init=b'old', error=True)
        self.files['bin/gvisor-bin/gvisor-sentry-prewarmer'] = (b'changed', 0o755)
        self.install('corrupt', error=True)
        sentry.check(old, TAG)
        kvm = self.install('kvm', enabled=False, init=b'old')
        self.assertFalse((kvm/'bin/gvisor-bin').exists())

    def test_reject_foreign_platform_and_unverified_archive(self):
        old = self.install('original')
        with patch.object(sentry.platform, 'machine', return_value='aarch64'), self.assertRaisesRegex(ValueError, 'Linux'):
            sentry.check(old, TAG)
        with self.assertRaisesRegex(ValueError, 'archive digest'):
            sentry.qualify(self.download/ARCHIVE, '0'*64, TAG, None, None)

    def test_pseudo_version_requires_explicit_local_archive_trial(self):
        root = self.install('original')
        self.record['module'][1] = 'v0.0.0-20261231121212-0123456789ab'
        (root / 'share/sentry.json').write_text(json.dumps(self.record))
        for options in ({}, {'assembly': True}, {'candidate': True}):
            with self.assertRaisesRegex(ValueError, 'pinned release module'):
                sentry.check(root, TAG, **options)
        module = ' '.join(self.record['module'])
        with patch.object(sentry.subprocess, 'check_output', side_effect=[
                f'cli: go1.27.5\n dep {module}', f'sentry: go1.27.5\n mod {module}',
                'kuasar-launch/1 ' + BUILD]):
            sentry.check(root, TAG, assembly=True, candidate=True)


if __name__ == '__main__':
    unittest.main()
