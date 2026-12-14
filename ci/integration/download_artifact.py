#!/usr/bin/env python3
"""Bounded same-run Actions artifacts; Linux runners, Python standard library only.

The two read-only Twirp methods and protobuf JSON fields follow @actions/artifact
6.2.1, used by actions/download-artifact at
3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c. No SDK/HTTP automatic retry is layered
under the supervised transfer attempts. Runtime credentials and signed URLs are
never written to files or logs.
"""
import base64
import email.utils
import errno
import fnmatch
import hashlib
import http.client
import itertools
import json
import multiprocessing
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import socket
import ssl
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

ATTEMPT_SECONDS = 600
BACKOFF_SECONDS = (15, 30)
MAX_ARCHIVE_BYTES = 20 * 1024**3
MAX_EXPANDED_BYTES = 40 * 1024**3
MAX_MEMBERS = 200000
SERVICE = 'github.actions.results.api.v1.ArtifactService'
BACKEND_ID = r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'


class Failure(Exception):
    def __init__(self, reason, retryable=False, retry_after=0):
        super().__init__(reason)
        self.reason, self.retryable = reason, retryable
        self.retry_after = retry_after


def require(condition, reason):
    if not condition:
        raise Failure(reason)


def classify(exc):
    """Typed failures only: text mentioning timeout cannot hide auth/integrity."""
    if isinstance(exc, Failure):
        return exc
    if isinstance(exc, urllib.error.HTTPError):
        delay = 0
        if exc.code in (429, 503) and exc.headers and exc.headers.get('Retry-After') is not None:
            value = exc.headers['Retry-After'].strip()
            try:
                delay = (int(value) if re.fullmatch(r'[0-9]+', value) else
                         max(0, email.utils.parsedate_to_datetime(value).timestamp() - time.time()))
            except (ValueError, TypeError, OverflowError):
                return Failure('invalid_retry_after')
        return Failure('http_' + str(exc.code), exc.code in (408, 429, 500, 502, 503, 504), delay)
    if isinstance(exc, urllib.error.URLError):
        return classify(exc.reason)
    if isinstance(exc, ssl.SSLError):
        return Failure('tls_error')
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return Failure('socket_timeout', True)
    if isinstance(exc, (ConnectionResetError, ConnectionAbortedError,
                        http.client.RemoteDisconnected, http.client.IncompleteRead)):
        return Failure('connection_interrupted', True)
    if isinstance(exc, socket.gaierror):
        return Failure('dns_temporary', True) if exc.errno == socket.EAI_AGAIN else Failure('dns_error')
    if isinstance(exc, OSError) and exc.errno in (errno.ECONNRESET, errno.ECONNABORTED, errno.ETIMEDOUT):
        return Failure('connection_interrupted', True)
    if isinstance(exc, (zipfile.BadZipFile, NotImplementedError)):
        return Failure('invalid_archive')
    return Failure('unexpected_error')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def secure_url(value):
    parsed = urllib.parse.urlsplit(value)
    require(parsed.scheme == 'https' and parsed.hostname and not parsed.username
            and not parsed.password and not parsed.fragment, 'invalid_service_url')
    return value


def open_url(url, *, token=None, data=None, offset=0):
    # A new opener/request for every call; Authorization never reaches blob URLs.
    headers = {'User-Agent': 'kuasar-bounded-artifact/1', 'Connection': 'close',
               'Accept-Encoding': 'identity'}
    if offset:
        headers['Range'] = f'bytes={offset}-'
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if data is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(data).encode()
    request = urllib.request.Request(secure_url(url), data=data, headers=headers)
    return urllib.request.build_opener(NoRedirect).open(request, timeout=30)


def runtime_identity():
    token = os.environ.get('ACTIONS_RUNTIME_TOKEN', '')
    service = os.environ.get('ACTIONS_RESULTS_URL', '')
    require(bool(token and service), 'missing_runtime_identity')
    try:
        payload = token.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        scopes = [s.split(':') for s in claims['scp'].split()
                  if s.startswith('Actions.Results:')]
        require(len(scopes) == 1 and len(scopes[0]) == 3, 'invalid_runtime_identity')
        _, run, job = scopes[0]
        require(all(re.fullmatch(BACKEND_ID, x) for x in (run, job)),
                'invalid_runtime_identity')
        secure_url(service)
    except (ValueError, KeyError, IndexError, TypeError):
        raise Failure('invalid_runtime_identity') from None
    return token, service, {'workflow_run_backend_id': run, 'workflow_job_run_backend_id': job}


def rpc(service, token, method, data):
    url = urllib.parse.urljoin(service, '/twirp/' + SERVICE + '/' + method)
    with open_url(url, token=token, data=data) as response:
        raw = response.read(4 * 1024**2 + 1)
        require(len(raw) <= 4 * 1024**2, 'metadata_too_large')
        return json.loads(raw)


def field(row, snake):
    camel = snake.split('_')[0] + ''.join(p.title() for p in snake.split('_')[1:])
    return row.get(snake, row.get(camel))


def normalize(row):
    digest = field(row, 'digest')
    if isinstance(digest, dict):
        digest = digest.get('value')
    require(isinstance(digest, str), 'missing_digest')
    digest = digest.removeprefix('sha256:')
    require(re.fullmatch(r'[0-9a-f]{64}', digest), 'invalid_digest')
    result = {key: field(row, key) for key in
              ('workflow_run_backend_id', 'workflow_job_run_backend_id', 'database_id', 'name', 'size')}
    # ListArtifacts is authorized with the current runtime token's backend IDs.
    # A failed-job rerun may receive artifacts from an earlier attempt of this
    # same logical GitHub run, with different producer backend IDs. Preserve
    # those IDs for signing and freeze them with the artifact; do not compare
    # them to the caller's backend plan identity or to numeric GITHUB_RUN_ID.
    require(isinstance(result['workflow_run_backend_id'], str)
            and re.fullmatch(BACKEND_ID, result['workflow_run_backend_id']),
            'invalid_artifact_run')
    require(isinstance(result['name'], str) and 0 < len(result['name']) <= 256, 'invalid_artifact_name')
    require(isinstance(result['workflow_job_run_backend_id'], str)
            and re.fullmatch(BACKEND_ID, result['workflow_job_run_backend_id']),
            'invalid_artifact_job')
    result['database_id'] = str(result['database_id'])
    require(re.fullmatch(r'[1-9][0-9]*', result['database_id']), 'invalid_artifact_id')
    result['size'] = int(result['size'])
    require(0 < result['size'] <= MAX_ARCHIVE_BYTES, 'artifact_size_limit')
    result['digest'] = digest
    return result


def expected_identity(value):
    """Bind an optional caller-frozen manifest to this same logical run.

    Numeric run identity comes from the runner environment; ListArtifacts still
    authorizes the actual artifact backend IDs. A failed-job rerun may consume
    an earlier attempt of this run. This does not infer an attempt number from
    backend UUIDs.
    """
    if value is None:
        return None
    require(isinstance(value, dict) and set(value) == {'schema', 'repository', 'run_id', 'artifacts'}
            and type(value['schema']) is int and value['schema'] == 1, 'invalid_expected_identity')
    repository, run_id = value['repository'], value['run_id']
    require(isinstance(repository, str) and re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository)
            and repository == os.environ.get('GITHUB_REPOSITORY'), 'expected_repository_mismatch')
    require(isinstance(run_id, str) and re.fullmatch(r'[1-9][0-9]*', run_id)
            and run_id == os.environ.get('GITHUB_RUN_ID'), 'expected_run_mismatch')
    rows = value['artifacts']
    require(isinstance(rows, list) and 0 < len(rows) <= 100, 'invalid_expected_artifacts')
    ids, names = set(), set()
    for row in rows:
        require(isinstance(row, dict) and set(row) == {'name', 'id', 'digest'},
                'invalid_expected_artifact')
        require(isinstance(row['name'], str) and 0 < len(row['name']) <= 256
                and not any(ord(c) < 32 for c in row['name']), 'invalid_expected_name')
        require(isinstance(row['id'], str) and re.fullmatch(r'[1-9][0-9]*', row['id']),
                'invalid_expected_id')
        require(isinstance(row['digest'], str) and re.fullmatch(r'[0-9a-f]{64}', row['digest']),
                'invalid_expected_digest')
        require(row['id'] not in ids and row['name'] not in names, 'duplicate_expected_artifact')
        ids.add(row['id']); names.add(row['name'])
    return value


def read_expected(path):
    if not path:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Failure('expected_identity_missing_or_unsafe') from None
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_size <= 65536, 'invalid_expected_identity_file')
        raw = stream.read(65537)
        require(len(raw) <= 65536, 'invalid_expected_identity_file')
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        raise Failure('invalid_expected_identity_json') from None
    # An explicit file must bind identity. Only an omitted input may use None.
    require(isinstance(value, dict), 'invalid_expected_identity')
    return expected_identity(value)


def check_expected(selected, value):
    value = expected_identity(value)
    if value is not None:
        observed = [{'name': row['name'], 'id': row['database_id'], 'digest': row['digest']}
                    for row in selected]
        require(sorted(observed, key=lambda row: row['id']) ==
                sorted(value['artifacts'], key=lambda row: row['id']), 'expected_artifact_mismatch')


def select_artifacts(response, spec):
    rows = response.get('artifacts')
    require(isinstance(rows, list), 'invalid_metadata')
    selected = [normalize(row) for row in rows
                if (field(row, 'name') == spec['name'] if spec['name'] else
                    fnmatch.fnmatchcase(field(row, 'name') or '', spec['pattern']))]
    ids = [row['database_id'] for row in selected]
    require(len(set(ids)) == len(ids), 'ambiguous_artifact_identity')
    # Match @actions/artifact 6.2.1 getArtifact/filterLatest: reruns can leave
    # multiple artifacts with one name, and the greatest numeric artifact ID
    # is authoritative. Never depend on response order, timestamps or the
    # caller's backend plan ID. attempt() freezes these winners before I/O;
    # a replacement or rollback on retry must fail, not pick another version.
    latest = {}
    for row in sorted(selected, key=lambda row: int(row['database_id']), reverse=True):
        latest.setdefault(row['name'], row)
    require(latest and len(latest) <= 100, 'artifact_selection_empty_or_large')
    return sorted(latest.values(), key=lambda row: int(row['database_id']))


def extract_archive(archive, destination):
    """Reject traversal, links, special files, duplicates and cross-artifact collisions."""
    with zipfile.ZipFile(archive) as source:
        members = source.infolist()
        require(len(members) <= MAX_MEMBERS, 'archive_member_limit')
        expanded = sum(m.file_size for m in members)
        require(expanded <= MAX_EXPANDED_BYTES, 'archive_expansion_limit')
        require(shutil.disk_usage(destination).free > expanded + 32 * 1024**2, 'insufficient_disk_space')
        seen = set()
        for member in members:
            name = member.orig_filename
            parts = name.rstrip('/').split('/')
            require(name and '\0' not in name and '\\' not in name and ':' not in name
                    and not PurePosixPath(name).is_absolute()
                    and all(p not in ('', '.', '..') for p in parts), 'unsafe_archive_path')
            canonical = '/'.join(parts)
            require(canonical not in seen, 'duplicate_archive_path')
            seen.add(canonical)
            mode = stat.S_IFMT(member.external_attr >> 16)
            require(mode in (0, stat.S_IFREG, stat.S_IFDIR), 'unsafe_archive_type')
            require(not (member.flag_bits & 1), 'encrypted_archive')
            target = destination.joinpath(*parts)
            if member.is_dir():
                require(mode != stat.S_IFREG, 'invalid_archive_type')
                target.mkdir(parents=True, exist_ok=True)
            else:
                require(mode != stat.S_IFDIR, 'invalid_archive_type')
                target.parent.mkdir(parents=True, exist_ok=True)
                require(not target.exists(), 'artifact_path_collision')
                with source.open(member) as src, target.open('xb') as dst:
                    shutil.copyfileobj(src, dst, 1024**2)


def transfer(row, url, archive, phase=lambda value: None):
    offset = 0
    if os.path.lexists(archive):
        info = archive.lstat()
        require(stat.S_ISREG(info.st_mode), 'invalid_partial_archive')
        offset = info.st_size
    require(offset <= row['size'], 'archive_size_mismatch')
    require(shutil.disk_usage(archive.parent).free > row['size'] - offset + 32 * 1024**2,
            'insufficient_disk_space')
    if offset < row['size']:
        with open_url(url, offset=offset) as response:
            require(response.headers.get('Content-Encoding') in (None, 'identity'),
                    'unexpected_content_encoding')
            if response.status == 206:
                match = re.fullmatch(r'bytes ([0-9]+)-([0-9]+)/([0-9]+)',
                                     response.headers.get('Content-Range', ''))
                require(offset > 0 and match is not None and
                        tuple(map(int, match.groups())) == (offset, row['size'] - 1, row['size']),
                        'archive_range_mismatch')
            else:
                require(response.status == 200 and not response.headers.get('Content-Range'),
                        'unexpected_archive_response')
                # A server may ignore Range. Replace the prefix, never append a full body.
                offset = 0
                require(shutil.disk_usage(archive.parent).free > row['size'] + 32 * 1024**2,
                        'insufficient_disk_space')
            length = response.headers.get('Content-Length')
            require(length is None or (re.fullmatch(r'[0-9]+', length) and
                    int(length) == row['size'] - offset), 'archive_length_mismatch')
            # FileIO writes have no userspace buffer. After the old worker is reaped,
            # st_size is the only resume offset; no separately persisted cursor can race it.
            with archive.open('ab' if offset else 'wb', buffering=0) as output:
                total = offset
                while True:
                    chunk = response.read1(1024**2)
                    if not chunk:
                        break
                    total += len(chunk)
                    require(total <= row['size'], 'archive_size_mismatch')
                    require(output.write(chunk) == len(chunk), 'partial_file_write')
    phase('verify')
    size = archive.stat().st_size
    if size < row['size']:
        raise Failure('truncated_archive', True)
    require(size == row['size'], 'archive_size_mismatch')
    digest = hashlib.sha256()
    with archive.open('rb') as source:
        for chunk in iter(lambda: source.read(1024**2), b''):
            digest.update(chunk)
    require(digest.hexdigest() == row['digest'], 'digest_mismatch')


def shared_archive(row, url, send):
    """Optional host cache, reached only after same-run authorization/identity checks."""
    endpoint = os.environ.get('KUASAR_ARTIFACT_CACHE_SOCKET')
    if not endpoint:
        return None
    request = {'repository': os.environ.get('GITHUB_REPOSITORY', ''),
               'artifact': {k: row[k] for k in ('database_id', 'size', 'digest')}, 'url': url}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(3)
            connection.connect(endpoint)
            connection.settimeout(30)
            connection.sendall(json.dumps(request).encode() + b'\n')
            with connection.makefile('rb') as stream:
                while True:
                    line = stream.readline(16385)
                    if not line:
                        raise ConnectionError('cache disconnected')
                    require(len(line) <= 16384, 'invalid_cache_response')
                    response = json.loads(line)
                    status = response.get('status')
                    if status == 'waiting':
                        continue
                    if status == 'unavailable':
                        send({'phase': 'cache_unavailable', 'artifact_id': row['database_id']})
                        return None
                    if status == 'error':
                        raise Failure('cache_' + response.get('reason', 'failed'),
                                      response.get('retryable', False), response.get('retry_after', 0))
                    require(status == 'ready' and response.get('cache') in ('hit', 'miss', 'shared'),
                            'invalid_cache_response')
                    path = Path(response['path'])
                    require(path.is_absolute() and stat.S_ISREG(path.lstat().st_mode)
                            and path.stat().st_size == row['size'], 'invalid_cache_archive')
                    # Verify against the fresh, authorized digest on every client,
                    # including hits. Cache contents never replace artifact identity.
                    transfer(row, None, path)
                    send({'phase': 'cache_' + response['cache'], 'artifact_id': row['database_id']})
                    return path
    except (OSError, ConnectionError):
        send({'phase': 'cache_unavailable', 'artifact_id': row['database_id']})
        return None


def attempt(spec, frozen, directory, send):
    token, service, identity = runtime_identity()
    send({'phase': 'metadata'})
    selected = select_artifacts(rpc(service, token, 'ListArtifacts', identity), spec)
    check_expected(selected, spec.get('expected_identity'))
    if frozen is not None:
        require(selected == frozen, 'artifact_identity_changed')
    else:
        # If a supervisor lost the initial identity message, it must not reuse bytes.
        require(not any((directory.parent / 'archives').iterdir()), 'missing_frozen_identity')
        send({'identity': selected})
    payload = directory / 'payload'
    payload.mkdir()
    for row in selected:
        archive = directory.parent / 'archives' / (row['database_id'] + '.zip')
        url = None
        if not archive.exists() or archive.stat().st_size < row['size']:
            send({'phase': 'url', 'artifact_id': row['database_id']})
            signed = rpc(service, token, 'GetSignedArtifactURL',
                         {key: row[key] for key in ('workflow_run_backend_id', 'workflow_job_run_backend_id', 'name')})
            url = field(signed, 'signed_url')
            require(isinstance(url, str), 'invalid_signed_url')
        cached = shared_archive(row, url, send) if url else None
        if cached is not None:
            archive = cached
        else:
            send({'phase': 'download', 'artifact_id': row['database_id'],
                  'resume_bytes': archive.stat().st_size if archive.exists() else 0})
            transfer(row, url, archive, lambda value: send({'phase': value, 'artifact_id': row['database_id']}))
        send({'phase': 'extract', 'artifact_id': row['database_id']})
        extract_archive(archive, payload)


def worker(spec, frozen, directory, channel, operation):
    os.setsid()
    os.umask(0o022)  # Only this worker; extracted files must not inherit group write access.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        operation(spec, frozen, directory, channel.send)
        channel.send({'done': True})
    except Exception as exc:
        failure = classify(exc)
        channel.send({'done': False, 'reason': failure.reason, 'retryable': failure.retryable,
                      'retry_after': failure.retry_after})
    finally:
        channel.close()


def stop_worker(process):
    if process.pid is None:
        return
    # Reap before inspecting partial sizes, removing staging or starting another request.
    if process.is_alive():
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            process.terminate()  # Cancellation can race with setsid at worker startup.
        process.join(1)
    if process.is_alive():
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            process.kill()
        process.join(5)
    require(not process.is_alive(), 'worker_did_not_stop')
    process.join()


def log_event(number, started, **values):
    print(json.dumps({'artifact_attempt': number, 'elapsed_seconds': round(time.monotonic() - started, 3),
                      **values}, sort_keys=True), flush=True)


def download(spec, destination, *, seconds=ATTEMPT_SECONDS, delays=BACKOFF_SECONDS,
             operation=attempt, sleep=time.sleep):
    require(bool(spec['name']) != bool(spec['pattern']), 'select_name_or_pattern')
    expected_identity(spec.get('expected_identity'))
    destination = Path(destination).absolute()
    require(destination.name not in ('', '.', '..') and not os.path.lexists(destination),
            'destination_must_be_new')
    budget = os.environ.get('INPUT_RETRY-BUDGET-MINUTES', '35')
    require(re.fullmatch(r'[1-9][0-9]*', budget), 'invalid_retry_budget')
    overall_deadline = time.monotonic() + 60 * int(budget)
    destination.parent.mkdir(parents=True, exist_ok=True)
    frozen = None
    context = multiprocessing.get_context('fork')
    root = tempfile.mkdtemp(prefix='.kuasar-artifact-', dir=destination.parent)
    stopped = True
    try:
        (Path(root) / 'archives').mkdir()
        for number in itertools.count(1):
            require(time.monotonic() < overall_deadline, 'total_deadline')
            directory = Path(tempfile.mkdtemp(prefix='attempt-', dir=root))
            receiver, sender = context.Pipe(duplex=False)
            process = context.Process(target=worker,
                args=(spec, frozen, directory, sender, operation))
            started = time.monotonic()  # Covers metadata, headers, body, hash and extract.
            result = None
            try:
                stopped = False
                process.start()
                sender.close()
                deadline = min(started + seconds, overall_deadline)
                while time.monotonic() < deadline:
                    if receiver.poll(min(0.1, max(0, deadline - time.monotonic()))):
                        try:
                            message = receiver.recv()
                        except EOFError:
                            break
                        if 'identity' in message:
                            frozen = message['identity']
                        elif 'done' in message:
                            result = message
                            break
                        else:
                            log_event(number, started, **message)
                    if not process.is_alive():
                        break
                # Drain already emitted terminal errors before classifying timeout.
                while receiver.poll():
                    try:
                        message = receiver.recv()
                    except EOFError:
                        break
                    if 'identity' in message:
                        frozen = message['identity']
                    if 'done' in message:
                        result = message
                if result is None:
                    result = {'done': False, 'reason': 'attempt_deadline' if process.is_alive()
                              else 'worker_failed', 'retryable': process.is_alive()}
                if result['done'] and time.monotonic() >= deadline:
                    result = {'done': False, 'reason': 'attempt_deadline', 'retryable': True}
            finally:
                stop_worker(process)
                stopped = True
                receiver.close()
                sender.close()
            if result['done']:
                require(not os.path.lexists(destination), 'destination_must_be_new')
                os.rename(directory / 'payload', destination)
                log_event(number, started, phase='complete')
                return frozen
            log_event(number, started, phase='failed', reason=result['reason'])
            shutil.rmtree(directory)
            if not result['retryable'] or not delays:
                raise Failure(result['reason'])
            # The caller's timeout or cancellation bounds the whole transfer.
            delay = max(delays[min(number, len(delays)) - 1], result.get('retry_after', 0))
            require(delay < overall_deadline - time.monotonic(), 'total_deadline')
            log_event(number, started, phase='backoff', seconds=delay)
            sleep(delay)
    finally:
        if stopped:
            shutil.rmtree(root)


def main():
    def cancel(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)
    try:
        spec = {'name': os.environ.get('INPUT_NAME', ''), 'pattern': os.environ.get('INPUT_PATTERN', '')}
        if os.environ.get('INPUT_EXPECTED-IDENTITY'):
            spec['expected_identity'] = read_expected(os.environ['INPUT_EXPECTED-IDENTITY'])
        identity = download(spec, os.environ.get('INPUT_PATH', ''))
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                output.write('artifacts=' + json.dumps(identity, sort_keys=True, separators=(',', ':')) + '\n')
    except KeyboardInterrupt:
        print('artifact: canceled', flush=True)
        return 130
    except Exception as exc:
        print('artifact: ' + classify(exc).reason, flush=True)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
