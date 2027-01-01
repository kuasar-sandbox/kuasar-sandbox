"""Create a read-only file proxy for the complete pinned Piloter go.sum."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
import shutil
import subprocess
import zipfile


def checksum(path):
    """Verify the Go h1 file list without extracting a module or running its code."""
    digest = hashlib.sha256()

    def add(name, stream):
        if '\n' in name:
            raise ValueError('newline in module entry')
        value = hashlib.file_digest(stream, 'sha256').hexdigest()
        digest.update(f'{value}  {name}\n'.encode())

    if path.suffix == '.zip':
        with zipfile.ZipFile(path) as archive:
            for entry in sorted(archive.infolist(), key=lambda f: f.filename):
                with archive.open(entry) as stream:
                    add(entry.filename, stream)
    else:
        with path.open('rb') as stream:
            add('go.mod', stream)
    return 'h1:' + base64.b64encode(digest.digest()).decode()


def files(sums):
    # The pinned go.sum also contains test-only packages and go.mod-only versions.
    for line in sums.read_text().splitlines():
        module, version, expected = line.split()
        mod = version.endswith('/go.mod')
        version = version.removesuffix('/go.mod')
        prefix = re.sub('[A-Z]', lambda m: '!' + m[0].lower(), module) + '/@v/' + version
        yield prefix + ('.mod' if mod else '.zip'), expected
        if not mod:
            yield prefix + '.info', json.dumps({'Version': version}).encode()


def stage(sums, output, cache=None, offline=False):
    """Only emit paths from the verified input. Never copy a workstation cache."""
    def materialize(item):
        name, expected = item
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(expected, bytes):
            target.write_bytes(expected)
        else:
            source = cache / name if cache else None
            if source and (source.is_symlink() or source.resolve() != source.absolute()):
                raise ValueError(f'unsafe module input: {name}')
            if source and source.is_file():
                shutil.copyfile(source, target)
            else:
                if offline:
                    raise ValueError(f'offline module missing: {name}')
                subprocess.run(['curl', '--proto', '=https', '-fsSL', '--retry', '3', '--max-time', '180',
                                '-o', str(target), 'https://proxy.golang.org/' + name], check=True, timeout=800)
            if checksum(target) != expected:
                raise ValueError(f'Piloter go.sum mismatch: {name}')
        target.chmod(0o444)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(materialize, files(sums)))
    # Docker COPY preserves the producer's modes and resets ownership to root.
    for directory in (output, *output.rglob('*')):
        if directory.is_dir():
            directory.chmod(0o755)
