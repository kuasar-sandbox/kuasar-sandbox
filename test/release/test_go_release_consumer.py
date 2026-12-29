"""Stable signatures resolve public modules; Preview fixtures consume their selected SHA."""
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'release'))
import go_release_consumer as consumer


class ReleaseConsumer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sources = self.root / 'sources'
        self.connector = self.sources / 'connector'
        self.connector.mkdir(parents=True)
        self.module = self.root / 'client'
        self.module.mkdir()
        self.path = 'github.com/kuasar-sandbox/connector'
        self.manifest = 'module ' + self.path + '\n\ngo 1.22\n'
        (self.connector / 'go.mod').write_text(self.manifest)
        (self.connector / 'connector.go').write_text('package connector\nconst Origin = "checkout"\n')
        def git(*args):
            return subprocess.check_output(['git', *args], cwd=self.connector, text=True).strip()
        git('init', '-q', '--template=')
        git('add', '.')
        git('-c', 'user.name=test', '-c', 'user.email=test@example.com', '-c', 'commit.gpgsign=false',
            'commit', '-qm', 'candidate')
        self.sha = git('rev-parse', 'HEAD')
        (self.module / 'main.go').write_text('package main\nimport ("fmt"; "' + self.path +
                                             '")\nfunc main(){fmt.Print(connector.Origin)}\n')
        self.proxy = self.root / 'proxy'
        self.env = dict(os.environ, GOPROXY=self.proxy.as_uri(), GOSUMDB='off',
                        GOTOOLCHAIN='local', GOFLAGS='', GOMODCACHE=str(self.root / 'mods'),
                        GOENV='off', GOWORK=str(self.root / 'ambient.work'))

    def run_client(self, release, tag):
        env = consumer.prepare(self.module, 'connector', self.sources,
                               {'connector': {'version': tag, 'sha': self.sha}}, release, self.env)
        actual = subprocess.check_output(['go', 'run', '.'], cwd=self.module, env=env, text=True)
        return env, actual

    def test_stable_uses_the_published_module_even_with_a_checkout(self):
        tag = 'v0.1.8'
        versions = self.proxy / self.path / '@v'
        versions.mkdir(parents=True)
        (versions / (tag + '.info')).write_text('{"Version":"v0.1.8","Time":"2026-01-01T00:00:00Z"}')
        (versions / (tag + '.mod')).write_text(self.manifest)
        with zipfile.ZipFile(versions / (tag + '.zip'), 'w') as archive:
            prefix = self.path + '@' + tag + '/'
            archive.writestr(prefix + 'go.mod', self.manifest)
            archive.writestr(prefix + 'connector.go', 'package connector\nconst Origin = "published"\n')
        env, actual = self.run_client('release-v0.1.14', tag)
        self.assertEqual((env['GOWORK'], actual), ('off', 'published'))
        self.assertNotIn('replace', (self.module / 'go.mod').read_text())

    def test_fixture_entry_prepares_and_builds_only_requested_sdk(self):
        platform = self.root / 'platform'
        fixture = platform / 'test/e2e/platform/helpers/xproxy'
        fixture.mkdir(parents=True)
        (fixture / 'main.go').write_text('package main\nfunc main() {}\n')
        selection = self.root / 'selection.json'; selection.write_text('{}')
        output = self.root / 'output'; output.mkdir()
        # No xconductor source exists. Both module preparation and compilation
        # must consume exactly the selected fixture closure.
        def prepare(module, *args):
            self.assertEqual({p.name for p in module.iterdir()}, {'xproxy'})
            return {'KUASAR_BUILD_JOBS': '2'}
        command = ['go_release_consumer.py', 'fixtures', '--version', 'release-v0.2.0',
                   '--selection', str(selection), '--sources', str(self.sources),
                   '--platform', str(platform), '--output', str(output), '--fixtures', 'xproxy']
        with (patch.object(sys, 'argv', command), patch.object(consumer, 'prepare', side_effect=prepare),
              patch.object(consumer.subprocess, 'run') as run):
            consumer.main()
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], ['go', 'build', '-p', '2', '-trimpath',
                                              '-o', str(output / 'node-infra-xproxy'), './xproxy'])

    def test_runtime_selection_maps_to_the_guest_module(self):
        runtime = self.sources / 'guest-runtime'
        runtime.mkdir()
        module = consumer.go_module_policy.PREFIX + 'guest-runtime'
        (runtime / 'go.mod').write_text('module ' + module + '\ngo 1.22\n')
        document = json.dumps({'Module': {'Path': module}, 'Go': '1.22'}).encode()
        selection = {'runtime': {'version': 'runtime-v0.2.0', 'sha': self.sha}}
        with (patch.object(consumer.go_workspace, 'closure', return_value=['guest-runtime']),
              patch.object(consumer.subprocess, 'check_output', return_value=document),
              patch.object(consumer.subprocess, 'run'),
              patch.object(consumer.go_workspace, 'validate_build_list') as validate):
            env = consumer.prepare(self.module, 'guest-runtime', self.sources,
                                   selection, 'release-v0.2.0', self.env)
        self.assertEqual(env['GOWORK'], 'off')
        self.assertIn('require ' + module + ' v0.2.0', (self.module / 'go.mod').read_text())
        self.assertEqual(validate.call_args.args[1:3], ({module: 'v0.2.0'}, {}))

    def test_helper_bindings_map_runtime_unit_to_guest_owner(self):
        import build_helpers
        owner = self.sources / 'sandboxer'
        owner.mkdir()
        output = self.root / 'helpers'
        output.mkdir()
        selection = self.root / 'selection.json'
        row = {'version': 'runtime-v0.2.0', 'sha': self.sha}
        selection.write_text(json.dumps({'runtime': row}))
        env = {**self.env, 'KUASAR_GO_RELEASE_VERSION': 'release-v0.2.0',
               'KUASAR_GO_RELEASE_SELECTION': str(selection)}
        declaration = {'recipe': 'release/helpers.sh', 'helpers': []}
        record = {'source': {}, 'declaration': {}}
        with (patch.object(build_helpers.helper_inputs, 'owner', return_value=record),
              patch.object(build_helpers.helper_inputs.contract, 'declaration', return_value=declaration),
              patch.object(build_helpers.go_workspace, 'closure', return_value=['sandboxer', 'guest-runtime']),
              patch.object(build_helpers.go_workspace, 'bound_helper_environment', return_value={}) as bound):
            self.assertEqual(build_helpers.build_owner(owner, 'x86_64', output, env, record,
                                                       run=lambda *args: None), {})
        bound.assert_called_once_with(self.sources, 'sandboxer', 'release-v0.2.0',
                                      {'guest-runtime': {'tag': row['version'], 'sha': self.sha}}, env)

    def test_preview_uses_selected_unpublished_source_for_consumer(self):
        env, actual = self.run_client('release-v0.2.0-preview.20261112', 'v0.2.0-preview.20261112')
        self.assertEqual(actual, 'checkout')
        self.assertIn(self.path + ' v0.2.0 => ', Path(env['GOWORK']).read_text())
        self.assertNotIn('preview', (self.module / 'go.mod').read_text())
        self.assertNotIn('replace', (self.module / 'go.mod').read_text())

    def test_preview_consumer_build_info_is_portable_and_links_cannot_be_injected(self):
        tag = 'v0.2.0-preview.20261112'
        selection = {'connector': {'version':tag, 'sha':self.sha}}
        binaries = []
        for phase in ('first', 'second'):
            root = self.root / phase
            sources, module = root / 'sdk', root / 'client'
            shutil.copytree(self.connector, sources / 'connector')
            shutil.copytree(self.module, module)
            env = consumer.prepare(module, 'connector', sources, selection, 'release-' + tag, self.env)
            binary = root / 'client-bin'
            subprocess.run(['go','build','-trimpath','-o',str(binary),'.'], cwd=module, env=env, check=True)
            body = subprocess.check_output(['go','version','-m',binary], text=True).splitlines()[1:]
            self.assertNotIn(str(root), '\n'.join(body))
            self.assertIn('./.selected-go-sources/connector', '\n'.join(body))
            binaries.append(binary.read_bytes())
        self.assertEqual(binaries[0], binaries[1])
        (self.module / '.selected-go-sources').symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(FileExistsError):
            consumer.prepare(self.module, 'connector', self.sources, selection, 'release-' + tag, self.env)
        self.assertFalse((self.root/'connector').exists())

    def test_preview_fixture_can_directly_import_an_sdk_transitive_dependency(self):
        external = 'example.test/fixture-target'
        (self.connector / 'go.mod').write_text(self.manifest + f'require {external} v1.0.0\n')
        subprocess.run(['git','-c','user.name=test','-c','user.email=test@example.com','commit','-qam','dependency'],
                       cwd=self.connector, check=True)
        self.sha = subprocess.check_output(['git','rev-parse','HEAD'], cwd=self.connector, text=True).strip()
        versions = self.proxy / external / '@v'
        versions.mkdir(parents=True)
        external_mod = 'module ' + external + '\ngo 1.22\n'
        (versions / 'v1.0.0.info').write_text('{"Version":"v1.0.0","Time":"2026-01-01T00:00:00Z"}')
        (versions / 'v1.0.0.mod').write_text(external_mod)
        with zipfile.ZipFile(versions / 'v1.0.0.zip', 'w') as archive:
            archive.writestr(external + '@v1.0.0/go.mod', external_mod)
            archive.writestr(external + '@v1.0.0/external.go', 'package ext\nconst Word = " direct"\n')
        test = self.module / 'main.go'
        test.write_text('package main\nimport ("fmt"; "' + self.path + '"; "' + external +
                        '")\nfunc main(){fmt.Print(connector.Origin + ext.Word)}\n')
        env, result = self.run_client('release-v0.2.0-preview.20261112', 'v0.2.0-preview.20261112')
        self.assertEqual(result, 'checkout direct')
        self.assertIn(external + ' v1.0.0', (self.module / 'go.mod').read_text())
        self.assertNotIn('replace', (self.module / 'go.mod').read_text())
        self.assertIn('/connector v0.2.0 => ', Path(env['GOWORK']).read_text())

    def test_preview_consumer_discovers_dependency_of_selected_transitive_sdk(self):
        # An upstream Preview can add a new imported third-party module without
        # the consumer SDK's own go.mod already having that indirect requirement.
        # The temporary release consumer still needs the complete package graph.
        tag = 'v0.2.0-preview.20261112'
        core = 'v0.2.0'
        prefix = consumer.go_module_policy.PREFIX
        external = 'example.test/new-transitive'
        selection = {'connector': {'version': tag, 'sha': self.sha}}
        def sdk(name, requirements, source):
            directory = self.sources / name
            directory.mkdir()
            (directory / 'go.mod').write_text(f'module {prefix}{name}\n\ngo 1.22\n' + requirements)
            (directory / (name + '.go')).write_text(source)
            subprocess.run(['git','init','-q','--template='], cwd=directory, check=True)
            subprocess.run(['git','add','.'], cwd=directory, check=True)
            subprocess.run(['git','-c','user.name=test','-c','user.email=test@example.com',
                            '-c','commit.gpgsign=false','commit','-qm','candidate'], cwd=directory, check=True)
            sha = subprocess.check_output(['git','rev-parse','HEAD'], cwd=directory, text=True).strip()
            selection[name] = {'version': tag, 'sha': sha}
        sdk('accelerator', '', 'package accelerator\n')
        sdk('sandboxer', f'require {external} v1.0.0\n',
            f'package sandboxer\nimport "{external}"\nconst Word = ext.Word\n')
        sdk('orchestrator', f'require {prefix}sandboxer {core}\n',
            f'package orchestrator\nimport "{prefix}sandboxer"\nconst Word = sandboxer.Word\n')
        versions = self.proxy / external / '@v'
        versions.mkdir(parents=True)
        mod = f'module {external}\ngo 1.22\n'
        (versions / 'v1.0.0.info').write_text('{"Version":"v1.0.0","Time":"2026-01-01T00:00:00Z"}')
        (versions / 'v1.0.0.mod').write_text(mod)
        with zipfile.ZipFile(versions / 'v1.0.0.zip', 'w') as archive:
            archive.writestr(external + '@v1.0.0/go.mod', mod)
            archive.writestr(external + '@v1.0.0/external.go', 'package ext\nconst Word = "new transitive"\n')
        (self.module / 'main.go').write_text(f'package main\nimport ("fmt"; "{prefix}orchestrator")\n'
                                            'func main(){fmt.Print(orchestrator.Word)}\n')
        env = consumer.prepare(self.module, 'orchestrator', self.sources, selection,
                               'release-' + tag, self.env)
        self.assertEqual(subprocess.check_output(['go','run','.'], cwd=self.module, env=env, text=True),
                         'new transitive')
        mod = (self.module / 'go.mod').read_text()
        self.assertIn(external + ' v1.0.0', mod)
        self.assertNotIn('replace', mod)
        self.assertNotIn('preview', mod)
        self.assertIn('/sandboxer v0.2.0 => ', Path(env['GOWORK']).read_text())

        # A mixed Preview selection must still use a selected Stable dependency
        # from the public module proxy, not the locally admitted SDK checkout.
        stable_path = prefix + 'sandboxer'
        stable_versions = self.proxy / stable_path / '@v'
        stable_versions.mkdir(parents=True)
        stable_mod = f'module {stable_path}\ngo 1.22\nrequire {external} v1.0.0\n'
        (stable_versions / (core + '.info')).write_text('{"Version":"v0.2.0","Time":"2026-01-01T00:00:00Z"}')
        (stable_versions / (core + '.mod')).write_text(stable_mod)
        with zipfile.ZipFile(stable_versions / (core + '.zip'), 'w') as archive:
            archive.writestr(stable_path + '@' + core + '/go.mod', stable_mod)
            archive.writestr(stable_path + '@' + core + '/sandboxer.go',
                             f'package sandboxer\nimport "{external}"\nconst Word = "published " + ext.Word\n')
        mixed = self.root / 'mixed-client'
        mixed.mkdir()
        shutil.copyfile(self.module / 'main.go', mixed / 'main.go')
        selection['sandboxer']['version'] = core
        env = consumer.prepare(mixed, 'orchestrator', self.sources, selection,
                               'release-' + tag, self.env)
        self.assertEqual(subprocess.check_output(['go','run','.'], cwd=mixed, env=env, text=True),
                         'published new transitive')
        self.assertNotIn('/sandboxer v0.2.0 => ', Path(env['GOWORK']).read_text())
        self.assertNotIn('replace', (mixed / 'go.mod').read_text())

    def test_historical_platform_recipe_redirects_only_the_two_selected_go_builds(self):
        platform = self.sources / 'platform'
        output = self.root / 'output'
        output.mkdir()
        work = self.root / 'driver'
        work.mkdir()
        for fixture in ('xproxy', 'xconductor'):
            source = platform / 'test/e2e/platform/helpers' / fixture
            source.mkdir(parents=True)
            (source / 'main.go').write_text('package main\nimport "fmt"\nfunc main(){fmt.Print("' + fixture + '")}\n')
        def prepare(module, owner, sources, selected, version, env):
            self.assertEqual((owner, sources, version), ('orchestrator', self.sources, 'release-v0.1.14'))
            (module / 'go.mod').write_text('module example.test/sdk-fixtures\ngo 1.22\n')
            return dict(env, GOWORK='off')
        env = dict(self.env, KUASAR_GO_RELEASE_VERSION='release-v0.1.14', KUASAR_BUILD_JOBS='2')
        with patch.object(consumer, 'prepare', side_effect=prepare):
            env = consumer.legacy_platform_environment(work, platform, output, {}, env)
        # Simulate the independent workspace the old recipe explicitly exports.
        env['GOWORK'] = str(self.root / 'inapplicable.work')
        for fixture in ('xproxy', 'xconductor'):
            binary = output / ('node-infra-' + fixture)
            args = ['go', '-C', str(self.sources / 'orchestrator'), 'build', '-p', '2', '-trimpath',
                    '-o', str(binary), str(platform / 'test/e2e/platform/helpers' / fixture / 'main.go')]
            subprocess.run(args, cwd=platform, env=env, check=True)
            self.assertEqual(subprocess.check_output([binary], text=True), fixture)
            # An unrecognized build must still use Go's own cwd and workspace.
            result = subprocess.run(args[:-2] + [str(output/'unrelated'), args[-1]], cwd=platform, env=env,
                                    capture_output=True)
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(subprocess.check_output(['go', 'env', 'GOWORK'], cwd=platform, env=env,
                                                text=True).strip(), env['GOWORK'])

    def test_stable_rejects_preview_dependency(self):
        with self.assertRaisesRegex(ValueError, 'selects Preview'):
            self.run_client('release-v0.2.0', 'v0.2.0-preview.20261112')


if __name__ == '__main__':
    unittest.main()
