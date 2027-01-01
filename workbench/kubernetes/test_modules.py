"""Hermetic module acquisition and Go file-proxy layout."""
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location('wb_modules', Path(__file__).with_name('modules.py'))
modules = importlib.util.module_from_spec(spec)
spec.loader.exec_module(modules)


def h1(text):
    return 'h1:' + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


class ModuleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / 'cache'
        self.tree = Path('example.org/!lib/@v')
        directory = self.cache / self.tree
        directory.mkdir(parents=True)
        (directory / 'v1.0.0.mod').write_bytes(b'abc')
        self.archive = directory / 'v1.0.0.zip'
        with zipfile.ZipFile(self.archive, 'w') as bundle:
            for name in ('z', 'a'):
                bundle.writestr('example.org/Lib@v1.0.0/' + name, b'abc')
        digest = hashlib.sha256(b'abc').hexdigest()
        mod = h1(digest + '  go.mod\n')
        archive = h1(''.join(digest + '  example.org/Lib@v1.0.0/' + name + '\n' for name in ('a', 'z')))
        self.lock = self.root / 'go.sum'
        self.lock.write_text(f'example.org/Lib v1.0.0 {archive}\nexample.org/Lib v1.0.0/go.mod {mod}\n')

    def test_only_locked_files_are_readable_by_build_users(self):
        (self.cache / 'private').write_text('do not copy')
        output = self.root / 'out'
        mask = os.umask(0o077)
        try:
            with patch.object(modules.subprocess, 'run') as download:
                modules.stage(self.lock, output, self.cache, True)
                download.assert_not_called()
        finally:
            os.umask(mask)
        self.assertFalse((output / 'private').exists())
        for item in [output, *output.rglob('*')]:
            self.assertEqual(item.stat().st_mode & 0o777, 0o755 if item.is_dir() else 0o444)
        self.assertEqual(json.loads((output / self.tree / 'v1.0.0.info').read_text())['Version'], 'v1.0.0')

    def test_missing_and_changed_modules_fail_offline(self):
        with zipfile.ZipFile(self.archive, 'w') as bundle:
            bundle.writestr('example.org/Lib@v1.0.0/a', b'changed')
        with self.assertRaisesRegex(ValueError, 'go.sum mismatch'):
            modules.stage(self.lock, self.root / 'bad', self.cache, True)
        self.archive.unlink()
        with self.assertRaisesRegex(ValueError, 'offline module missing'):
            modules.stage(self.lock, self.root / 'missing', self.cache, True)


if __name__ == '__main__':
    unittest.main()
