#!/usr/bin/env python3
"""Qualify additive Stable module checksums without rebuilding native products."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import quote

import go_module_policy as policy
import go_workspace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'release'))
import tag_sources

# Pure Go entry points only. Native cluster-ctl, VMM/kernel builds and the final
# dual-architecture combination remain part of the normal release acceptance.
PACKAGES = {
    'guest-runtime': ['./cmd/flatten-ctl', './cmd/sandbox-init'],
    'sandboxer': ['./cmd/sandbox-ctl'],
    'orchestrator': ['./cmd/node-ctl', './cmd/node-stub-ctl', './cmd/e2b-key-ctl'],
}
REPOSITORIES = {'kuasar-sandbox/' + owner for owner in PACKAGES}
HASH = re.compile(r'h1:[A-Za-z0-9+/]{43}=')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sums(data):
    result = {}
    for line in data.decode('utf-8').splitlines():
        fields = line.split()
        require(len(fields) == 3 and line == ' '.join(fields), 'invalid checksum line')
        module, version, digest = fields
        require(HASH.fullmatch(digest) is not None and
                len(base64.b64decode(digest[3:], validate=True)) == 32,
                'invalid module checksum')
        require((module, version) not in result, 'duplicate module checksum')
        result[module, version] = digest
    return result


def additions(before, after, expected):
    old, new = sums(before), sums(after)
    require(old.items() <= new.items(), 'existing checksums were removed or changed')
    require([key for key in new if key in old] == list(old), 'existing checksums were reordered')
    added = sorted(set(new) - set(old))
    require(added, 'no new checksums')
    for module, version in added:
        require(module in expected and version in (expected[module], expected[module] + '/go.mod'),
                'checksum does not belong to a declared Stable component')
    return [' '.join((*key, new[key])) for key in added]


def leaves(tree):
    require(not tree['truncated'], 'incomplete checksum candidate tree')
    return {path: row for path, row in tree['entries'].items() if row['type'] != 'tree'}


def ordinary(row):
    return row is not None and row['type'] == 'blob' and row['mode'] in ('100644', '100755')


def classify(repository, before, head, candidate, read_blob):
    """Return a narrow, exact-tree classification or retain normal product CI."""
    if repository not in REPOSITORIES:
        return None
    try:
        old, proposed, merged = map(leaves, (before, head, candidate))
        # The narrow lane certifies a GOWORK=off CLI build. Split CLIs require
        # their same-commit SDK in the normal workspace and full CI.
        if repository == 'kuasar-sandbox/sandboxer' and 'cmd/sandbox-ctl/go.mod' in old:
            return None
        for current in (proposed, merged):
            changed = {path for path in old.keys() | current.keys() if old.get(path) != current.get(path)}
            require(changed == {'go.sum'}, 'candidate has changes beyond go.sum')
            require(ordinary(current.get('go.sum')), 'checksum file must be an ordinary blob')
            expected_mode = old.get('go.sum', {'mode': '100644'})['mode']
            require(current['go.sum']['mode'] == expected_mode, 'checksum file mode changed')
        require(old.get('go.sum') is None or ordinary(old['go.sum']), 'invalid original checksum file')
        require(ordinary(old.get('go.mod')), 'missing regular module declaration')
        require(proposed['go.sum'] == merged['go.sum'], 'head and merge checksums differ')
        declaration = read_blob(repository, old['go.mod']['sha']).decode('utf-8')
        expected = policy.managed_requires(declaration)
        require(expected and not policy.declaration_changes(declaration, expected), 'invalid module selection')
        for module, version in expected.items():
            require(policy.TAG.fullmatch(version) is not None and '-preview.' not in version,
                    'checksum lane requires Stable module declarations')
        original = read_blob(repository, old['go.sum']['sha']) if 'go.sum' in old else b''
        updated = read_blob(repository, proposed['go.sum']['sha'])
        added = additions(original, updated, expected)
        return dict(repository=repository, base_tree=before['sha'], head_tree=head['sha'],
                    candidate_tree=candidate['sha'], changed=['go.sum'], head_changed=['go.sum'],
                    checked_files=['go.sum'], findings=[], checksums=dict(
                        go_mod=old['go.mod']['sha'], before=old.get('go.sum', {}).get('sha'),
                        after=proposed['go.sum']['sha'], added=added, dependencies=expected))
    except (ValueError, UnicodeError, OSError, subprocess.SubprocessError):
        return None


def public_environment(work):
    # Do not expose the Actions API token or inherit private module/replacement
    # settings while resolving public modules or compiling the candidate.
    env = {key: os.environ[key] for key in ('PATH', 'HOME', 'TMPDIR', 'SYSTEMROOT',
            'HTTPS_PROXY', 'HTTP_PROXY', 'NO_PROXY') if key in os.environ}
    env.update(GOENV='off', GOWORK='off', GO111MODULE='on', GOFLAGS='-mod=readonly',
               GOTOOLCHAIN='auto', CGO_ENABLED='0', GOPROXY='https://proxy.golang.org',
               GOSUMDB='sum.golang.org', GOPRIVATE='', GONOPROXY='', GONOSUMDB='',
               GOMODCACHE=str(work / 'module-cache'), GOCACHE=str(work / 'build-cache'))
    return env


def published(module, version):
    import preview_coordinator as release
    owner = module.removeprefix(policy.PREFIX)
    unit = policy.OWNER_UNITS[owner]
    tag = 'runtime-' + version if unit == 'runtime' else version
    repository = tag_sources.repository(unit)
    state = release.api_optional(f'repos/{repository}/releases/tags/{quote(tag, safe="")}')
    require(state is not None and state.get('tag_name') == tag and state.get('draft') is False and
            state.get('prerelease') is False, f'{module}@{version} is not a published Stable component')
    expected = {release.archive_name(unit, tag, arch) for arch in ('x86_64', 'aarch64')}
    require(release.complete_assets(state, [expected]), f'{module}@{version} lacks complete native assets')
    sha = tag_sources.resolve_remote(unit, tag)
    if unit == 'runtime':
        require(release.tag_sha(repository, version) == sha, 'Runtime module tag differs from its release source')
    return dict(repository=repository, tag=tag, version=version, sha=sha)


def download_checksums(go, module, version, directory, env):
    # This directory has no candidate go.mod/go.sum: the public checksum
    # database, not the proposed checksum file, authenticates this download.
    result = subprocess.run([go, 'mod', 'download', '-json', module + '@' + version],
                            cwd=directory, env=env, text=True, capture_output=True, timeout=180)
    require(result.returncode == 0, f'cannot verify {module}@{version}: {result.stderr or result.stdout}')
    value = json.loads(result.stdout)
    require(value.get('Path') == module and value.get('Version') == version and not value.get('Error'),
            'downloaded module differs from the selected version')
    rows = [f'{module} {version} {value.get("Sum", "")}',
            f'{module} {version}/go.mod {value.get("GoModSum", "")}']
    sums(('\n'.join(rows) + '\n').encode())
    return set(rows)


def checkout(record, directory, expected_tree):
    subprocess.run(['git', 'init', '-q', '--template=', str(directory)], check=True)
    tag_sources.git(directory, 'config', 'core.hooksPath', '/dev/null')
    tag_sources.git(directory, 'remote', 'add', 'origin', 'https://github.com/' + record['repository'] + '.git')
    tag_sources.git(directory, 'fetch', '-q', '--depth=1', '--no-tags', 'origin',
                    f'refs/pull/{record["pull_request_number"]}/merge')
    tag_sources.git(directory, 'checkout', '-q', '--detach', 'FETCH_HEAD')
    require(tag_sources.git(directory, 'rev-parse', 'HEAD') == record['candidate_sha'] and
            tag_sources.git(directory, 'rev-parse', 'HEAD^{tree}') == expected_tree,
            'checksum candidate moved after classification')
    parents = [line[7:] for line in tag_sources.git(directory, 'cat-file', '-p', 'HEAD').split('\n\n', 1)[0].splitlines()
               if line.startswith('parent ')]
    require(parents == [record['base_sha'], record['head_sha']], 'checksum candidate parents changed')


def qualify(evidence, records, policy_sha):
    import docs_lane
    docs_lane.verify(evidence, records, policy_sha)
    require(evidence['lane'] == 'checksums', 'not a checksum-only candidate')
    row = evidence['repositories'][0]
    checks = row['checksums']
    go = shutil.which('go')
    require(go is not None, 'Go compiler is required for checksum qualification')
    with tempfile.TemporaryDirectory(prefix='stable-checksums-') as temporary:
        work = Path(temporary)
        env = public_environment(work)
        independent = work / 'public-modules'
        independent.mkdir()
        dependencies = {module: published(module, version) for module, version in checks['dependencies'].items()}
        required = {(line.split()[0], line.split()[1].removesuffix('/go.mod')) for line in checks['added']}
        authentic = set()
        for module, version in sorted(required):
            authentic.update(download_checksums(go, module, version, independent, env))
        require(set(checks['added']) <= authentic, 'proposed checksum differs from the public module')
        owner = records[0]['repository'].split('/')[1]
        candidate = work / owner
        checkout(records[0], candidate, row['candidate_tree'])
        before = {name: (candidate / name).read_bytes() for name in ('go.mod', 'go.sum')}
        # Validation and compilation use the untouched candidate. No download,
        # tidy, workspace replacement or -mod=mod may repair its inputs here.
        go_workspace.validate_build_list(candidate, checks['dependencies'], {}, env, go)
        packages = PACKAGES[owner]
        output = work / 'bin'
        output.mkdir()
        subprocess.run([go, 'build', '-mod=readonly', '-o', str(output) + '/', *packages],
                       cwd=candidate, env=env, check=True, timeout=900)
        require(before == {name: (candidate / name).read_bytes() for name in before},
                'qualification changed the candidate module files')
        require(not tag_sources.git(candidate, 'status', '--porcelain', '--untracked-files=all'),
                'qualification left modified candidate inputs')
        version = subprocess.check_output([go, 'env', 'GOVERSION'], cwd=candidate, env=env, text=True).strip()
    return dict(schema=1, classification=evidence, dependencies=dependencies, packages=packages,
                gowork='off', module_mode='readonly', cgo_enabled=False,
                compiler=version, conclusion='success')


def verify(result, evidence):
    require(result.get('schema') == 1 and result.get('classification') == evidence and
            evidence.get('lane') == 'checksums' and result.get('conclusion') == 'success',
            'missing exact successful checksum qualification')
    row = evidence['repositories'][0]
    owner = row['repository'].split('/')[1]
    require(result.get('gowork') == 'off' and result.get('module_mode') == 'readonly' and
            result.get('cgo_enabled') is False and result.get('packages') == PACKAGES[owner] and
            re.fullmatch(r'go[0-9]+\.[0-9]+(?:\.[0-9]+)?(?:[a-z0-9.]*)?', result.get('compiler', '')),
            'checksum qualification did not use the required Go build mode')
    expected = {module: published(module, version) for module, version in row['checksums']['dependencies'].items()}
    require(result.get('dependencies') == expected, 'published dependency identity changed during qualification')


def main():
    import docs_lane
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--classification', type=Path, required=True)
    parser.add_argument('--policy-sha', required=True)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--verify', type=Path)
    args = parser.parse_args()
    evidence = json.loads(args.classification.read_text())
    if args.verify:
        verify(json.loads(args.verify.read_text()), evidence)
    else:
        result = qualify(evidence, docs_lane.request(), args.policy_sha)
        args.output.write_text(json.dumps(result, sort_keys=True) + '\n')


if __name__ == '__main__':
    main()
