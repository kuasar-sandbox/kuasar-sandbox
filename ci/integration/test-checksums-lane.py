#!/usr/bin/env python3
"""Checksum-only admission, public integrity and readonly consumer regressions."""
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import checksums_lane as subject
import docs_lane

REPO = 'kuasar-sandbox/sandboxer'
MODULE = 'github.com/kuasar-sandbox/accelerator'
VERSION = 'v0.2.0'
MOD = f'module github.com/kuasar-sandbox/sandboxer\n\ngo 1.20\n\nrequire {MODULE} {VERSION}\n'


def digest(value):
    return 'h1:' + base64.b64encode(hashlib.sha256(value.encode()).digest()).decode()


def entry(text, mode='100644', kind='blob'):
    data = text.encode()
    return dict(mode=mode, type=kind, sha=hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest())


def tree(files):
    entries = {path: entry(text) for path, text in files.items()}
    identity = hashlib.sha1(json.dumps(entries, sort_keys=True).encode()).hexdigest()
    return dict(sha=identity, entries=entries, truncated=False)


class ClassificationTests(unittest.TestCase):
    def setUp(self):
        self.old = f'example.com/existing v1.0.0 {digest("old")}\n'
        self.extra = f'{MODULE} {VERSION} {digest("new")}\n{MODULE} {VERSION}/go.mod {digest("mod")}\n'
        self.before = {'go.mod': MOD, 'go.sum': self.old, 'cmd/sandbox-ctl/main.go': 'package main\n'}
        self.after = dict(self.before, **{'go.sum': self.old + self.extra})

    def classify(self, before=None, head=None, candidate=None, *, change_tree=None):
        files = [self.before if before is None else before, self.after if head is None else head,
                 self.after if candidate is None else candidate]
        trees = [tree(row) for row in files]
        if change_tree:
            change_tree(trees)
        blobs = {entry(value)['sha']: value.encode() for row in files for value in row.values()}
        return subject.classify(REPO, *trees, lambda repo, sha: blobs[sha])

    def test_additions_preserve_every_existing_record_and_exact_module_selection(self):
        result = self.classify()
        self.assertEqual(result['checksums']['added'], self.extra.strip().splitlines())
        self.assertEqual(result['checksums']['dependencies'], {MODULE: VERSION})
        without_sum = {name: value for name, value in self.before.items() if name != 'go.sum'}
        self.assertIsNotNone(self.classify(before=without_sum, head=dict(without_sum, **{'go.sum': self.extra}),
                                          candidate=dict(without_sum, **{'go.sum': self.extra})))

    def test_deletion_replacement_duplicate_foreign_version_and_empty_changes_use_normal_ci(self):
        for text in (self.extra, self.old.replace(digest('old'), digest('changed')) + self.extra,
                     self.old + self.old + self.extra, self.old + self.extra.replace(VERSION, 'v0.2.1'),
                     self.old + self.extra.replace(MODULE, 'example.com/unrelated'), self.old,
                     self.old + self.extra.replace(digest('new'), 'h1:bad')):
            with self.subTest(text=text):
                changed = dict(self.after, **{'go.sum': text})
                self.assertIsNone(self.classify(head=changed, candidate=changed))

    def test_split_cli_requires_workspace_qualification(self):
        for files in self.before, self.after:
            files['cmd/sandbox-ctl/go.mod'] = 'module github.com/kuasar-sandbox/sandboxer/cmd/sandbox-ctl'
        self.assertIsNone(self.classify())

    def test_head_or_merge_cannot_hide_mixed_changes(self):
        for path in ('go.mod', 'README.md', 'cmd/sandbox-ctl/main.go', '.github/workflows/ci.yml'):
            for side in ('head', 'candidate'):
                with self.subTest(path=path, side=side):
                    self.assertIsNone(self.classify(**{side: dict(self.after, **{path: 'changed'})}))
        self.assertIsNone(self.classify(candidate=dict(self.after, **{'go.sum': self.old + self.extra.splitlines()[0] + '\n'})))

    def test_incomplete_trees_links_and_mode_changes_cannot_take_the_light_lane(self):
        for index in range(3):
            with self.subTest(index=index):
                self.assertIsNone(self.classify(change_tree=lambda rows: rows[index].update(truncated=True)))
        for mode in ('100755', '120000', '160000'):
            with self.subTest(mode=mode):
                self.assertIsNone(self.classify(change_tree=lambda rows: rows[1]['entries']['go.sum'].update(mode=mode)))

    def test_existing_executable_module_files_keep_the_checksum_lane(self):
        def executable(rows):
            for row in rows:
                for path in ('go.mod', 'go.sum'):
                    row['entries'][path]['mode'] = '100755'
        self.assertIsNotNone(self.classify(change_tree=executable))

    def test_both_candidate_trees_must_preserve_the_original_checksum_mode(self):
        for before, after in (('100644', '100755'), ('100755', '100644')):
            def change(rows):
                rows[0]['entries']['go.sum']['mode'] = before
                for row in rows[1:]:
                    row['entries']['go.sum']['mode'] = after
            with self.subTest(before=before, after=after):
                self.assertIsNone(self.classify(change_tree=change))
        for mode in ('120000', '160000'):
            def invalid(rows):
                for row in rows:
                    row['entries']['go.sum']['mode'] = mode
            with self.subTest(mode=mode):
                self.assertIsNone(self.classify(change_tree=invalid))

    def test_managed_replace_is_not_accepted_even_when_unchanged(self):
        declaration = MOD + f'\nreplace {MODULE} => ../accelerator\n'
        self.assertIsNone(self.classify(before=dict(self.before, **{'go.mod': declaration}),
                                       head=dict(self.after, **{'go.mod': declaration}),
                                       candidate=dict(self.after, **{'go.mod': declaration})))

    def test_classifier_and_final_verifier_bind_both_trees_and_current_attempt(self):
        record = dict(repository=REPO, pull_request_number=1, base_ref='main',
                      base_sha='a' * 40, head_sha='b' * 40, candidate_sha='c' * 40)
        files = {'a' * 40: self.before, 'b' * 40: self.after, 'c' * 40: self.after}
        blobs = {entry(value)['sha']: value.encode() for row in files.values() for value in row.values()}
        with patch.dict(os.environ, GITHUB_RUN_ID='1', GITHUB_RUN_ATTEMPT='2'), \
             patch.object(docs_lane, 'tree', side_effect=lambda repo, sha: tree(files[sha])), \
             patch.object(docs_lane, 'blob', side_effect=lambda repo, sha: blobs[sha]):
            result = docs_lane.qualify([record], 'd' * 40)
            self.assertEqual(result['lane'], 'checksums')
            docs_lane.verify(result, [record], 'd' * 40)
            for key, value in (('run_attempt', '1'), ('policy_sha', 'f' * 40), ('sources', [])):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    docs_lane.verify(dict(result, **{key: value}), [record], 'd' * 40)
            forged = copy.deepcopy(result)
            forged['repositories'][0]['checksums']['added'][0] = self.old.strip()
            with self.assertRaises(ValueError):
                docs_lane.verify(forged, [record], 'd' * 40)
            companion = dict(record, repository='kuasar-sandbox/orchestrator', pull_request_number=2)
            self.assertEqual(docs_lane.qualify([record, companion], 'd' * 40)['lane'], 'full')


class ConsumerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='checksum-consumer-test-')
        self.root = Path(self.tmp.name)
        version_dir = self.root / 'proxy' / MODULE / '@v'
        version_dir.mkdir(parents=True)
        dependency_mod = f'module {MODULE}\n\ngo 1.20\n'
        (version_dir / (VERSION + '.mod')).write_text(dependency_mod)
        (version_dir / (VERSION + '.info')).write_text(json.dumps({'Version': VERSION, 'Time': '2026-01-01T00:00:00Z'}))
        (version_dir / 'list').write_text(VERSION + '\n')
        with zipfile.ZipFile(version_dir / (VERSION + '.zip'), 'w') as archive:
            archive.writestr(MODULE + '@' + VERSION + '/go.mod', dependency_mod)
            archive.writestr(MODULE + '@' + VERSION + '/dependency.go', 'package accelerator\nconst Value = 1\n')
        self.environment = subject.public_environment
        initial = self.root / 'independent'
        initial.mkdir()
        self.expected = sorted(subject.download_checksums('go', MODULE, VERSION, initial, self.env(self.root)))
        self.public = dict(repository='kuasar-sandbox/accelerator', tag=VERSION, version=VERSION, sha='e' * 40)

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, work):
        result = self.environment(work)
        result.update(GOPROXY=(self.root / 'proxy').as_uri(), GOSUMDB='off', GOTOOLCHAIN='local',
                      GOCACHE=str(self.root / 'build-cache'))
        return result

    def run_consumer(self, rows):
        record = dict(repository=REPO, pull_request_number=1, base_ref='main',
                      base_sha='a' * 40, head_sha='b' * 40, candidate_sha='c' * 40)
        evidence = dict(lane='checksums', repositories=[dict(repository=REPO, candidate_tree='d' * 40,
                        checksums=dict(added=rows, dependencies={MODULE: VERSION}))])
        def checkout(record, directory, expected_tree):
            directory.mkdir()
            (directory / 'go.mod').write_text(MOD)
            (directory / 'go.sum').write_text('\n'.join(rows) + '\n')
            command = directory / 'cmd/sandbox-ctl'
            command.mkdir(parents=True)
            (command / 'main.go').write_text(f'package main\nimport dep "{MODULE}"\nfunc main() {{ _ = dep.Value }}\n')
        with patch.object(docs_lane, 'verify'), patch.object(subject, 'public_environment', side_effect=self.env), \
             patch.object(subject, 'published', return_value=self.public), patch.object(subject, 'checkout', side_effect=checkout), \
             patch.object(subject.tag_sources, 'git', return_value=''):
            return subject.qualify(evidence, [record], 'f' * 40), evidence

    def test_real_go_compiles_complete_public_sums_without_workspace_or_repairs(self):
        result, evidence = self.run_consumer(self.expected)
        self.assertEqual(result['conclusion'], 'success')
        with patch.object(subject, 'published', return_value=self.public):
            subject.verify(result, evidence)
            for key, value in (('gowork', '/tmp/go.work'), ('module_mode', 'mod'),
                               ('cgo_enabled', True), ('dependencies', {}), ('conclusion', 'skipped')):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    subject.verify(dict(result, **{key: value}), evidence)

    def test_real_go_refuses_partial_sums_instead_of_repairing_them(self):
        only_mod = [line for line in self.expected if '/go.mod ' in line]
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_consumer(only_mod)

    def test_wrong_public_digest_fails_before_candidate_build(self):
        wrong = self.expected.copy()
        fields = wrong[0].split()
        wrong[0] = ' '.join(fields[:2] + [digest('forged')])
        with self.assertRaisesRegex(ValueError, 'differs from the public module'):
            self.run_consumer(wrong)

    def test_public_environment_does_not_inherit_private_or_writable_overrides(self):
        with patch.dict(os.environ, GH_TOKEN='not-a-real-token', GOPRIVATE='*', GOSUMDB='off',
                        GOFLAGS='-mod=mod', GOWORK='/tmp/go.work', CGO_ENABLED='1'):
            env = subject.public_environment(self.root)
        self.assertNotIn('GH_TOKEN', env)
        self.assertEqual((env['GOWORK'], env['GOFLAGS'], env['GOSUMDB'], env['GOPRIVATE'], env['CGO_ENABLED']),
                         ('off', '-mod=readonly', 'sum.golang.org', '', '0'))


if __name__ == '__main__':
    unittest.main()
