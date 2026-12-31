#!/usr/bin/env python3
"""Check an optional, checksum-pinned Sentry before native activation."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
import tempfile

MODULE = 'github.com/kuasar-sandbox/gvisor'
FILES = {'gvisor-bin/' + name for name in (
    'gvisor_sentry', 'gvisor-sentry-prewarmer', 'gvisor-proc-umounter')}
VERSION = r'v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    require(path.is_file() and not path.is_symlink(), f'missing regular file: {path}')
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def check(root, tag, *, assembly=False, candidate=False):
    """Outer archive identities must be verified before inspecting any binaries."""
    require(platform.system() == 'Linux' and platform.machine() == 'x86_64',
            'Sentry requires a Linux x86_64 installation')
    binary = root / 'bin'
    tools = binary / 'gvisor-bin'
    metadata = root / 'share/sentry.json'
    require(not any(p.is_symlink() for p in (binary, tools, root / 'share', metadata)), 'linked Sentry input')
    record = json.loads(metadata.read_text())
    require(re.fullmatch('sentry-' + VERSION, tag) and record['tag'] == tag and
            record['protocol'] == 'kuasar-launch/1' and record['platform'] == 'linux/amd64'
            and re.fullmatch(r'kuasar-v1-[0-9a-f]{64}', record['build']), 'unexpected Sentry identity')
    module, version, checksum = record['module']
    # The local archive qualification command can exercise a published Go
    # pseudo-version before tagging. Neither release nor native install opts in.
    pattern = VERSION + (r'(?:-[0-9A-Za-z.-]+)?' if assembly and candidate else '')
    require(module == MODULE and re.fullmatch(pattern, version)
            and re.fullmatch(r'h1:[A-Za-z0-9+/]{43}=', checksum), 'expected a pinned release module')
    require(set(record['assets']) == FILES and
            {str(item.relative_to(binary)) for item in tools.iterdir()} == FILES, 'unexpected Sentry inventory')
    for relative in sorted(FILES):
        path = binary / relative
        require(digest(path) == record['assets'][relative], 'Sentry digest mismatch: ' + relative)
        require(path.stat().st_mode & 0o7777 == 0o755, 'Sentry executable permission: ' + relative)
    for directory in (tools, binary):
        require(directory.stat().st_mode & 0o111 == 0o111, 'inaccessible Sentry directory: ' + str(directory))
    init = binary / 'sandbox-init'
    require(init.is_file() and not init.is_symlink() and b'disk_slot_v1' in init.read_bytes()
            and (binary / 'sandbox-runtime.bundle').is_file(), 'Runtime lacks disk_slot_v1')
    cli = binary / 'sandbox-ctl'
    require(cli.is_file() and not cli.is_symlink(), 'missing sandbox-ctl')
    if assembly:
        # Compare the independent release record to both embedded module
        # graphs. A native install only needs the CLI's built-in verifier.
        for path, role in ((cli, 'dep'), (tools / 'gvisor_sentry', 'mod')):
            lines = subprocess.check_output(['go', 'version', '-m', path], text=True).splitlines()
            entries = [line.split() for line in lines[1:] if line.split()[:2] == [role, MODULE]]
            require(lines[0].endswith(' ' + record['go']) or lines[0].endswith('\t' + record['go']),
                    'Sentry toolchain mismatch')
            require(entries == [[role, *record['module']]], 'Sentry module mismatch')
    actual = subprocess.check_output([cli.resolve(), 'gvisor', '--check'], text=True, timeout=30).strip()
    require(actual == record['protocol'] + ' ' + record['build'], 'Sentry handshake mismatch')
    print('Verified', tag, version, actual)


def qualify(archive, sha256, tag, sandboxer, runtime, *, candidate=False):
    import archive_paths
    require(digest(archive) == sha256, 'Sentry archive digest mismatch')
    with tempfile.TemporaryDirectory(prefix='sentry-check-') as stage:
        root = Path(stage)
        archive_paths.extract([sandboxer, runtime, archive], root)
        check(root, tag, assembly=True, candidate=candidate)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag')
    parser.add_argument('--stage', type=Path)
    parser.add_argument('--archives', type=Path, nargs=3, metavar=('SENTRY', 'SANDBOXER', 'RUNTIME'))
    parser.add_argument('--sha256')
    parser.add_argument('--candidate', action='store_true', help='allow pre-tag Go modules in local archive trials')
    args = parser.parse_args()
    if args.archives and args.sha256 and not args.stage:
        sentry, sandboxer, runtime = args.archives
        qualify(sentry, args.sha256, args.tag, sandboxer, runtime, candidate=args.candidate)
    elif args.stage and not args.archives and not args.sha256 and not args.candidate:
        check(args.stage, args.tag)
    else:
        parser.error('expected --stage or --archives with --sha256')
