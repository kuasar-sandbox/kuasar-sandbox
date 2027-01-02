"""Compare disk-only and memory resume with Kuasar Sandbox v0.4.0.

Run on a dedicated Linux/KVM test host after loading the official Docker
archive. This starts a privileged node without external networking.
"""
import json
import platform
import subprocess
import time
import uuid

IMAGES = {
    'aarch64': 'sha256:6bd4950064c6bf586a44426213d87499b3a41d0dc59cc6bfc32922e9f3eb27b8',
    'x86_64': 'sha256:416cfb1cce7c9c97700dbcb562a5fedcedfcf7afef6a1505eb355591b6d5dc41',
}
STATE = '/var/lib/node-infra/quickstart'


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def docker(*args, timeout=120):
    result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout)
    require(not result.returncode, f'Docker {args[0]} failed: {result.stderr[-300:]}')
    return result.stdout.rstrip()


def wait_for(label, check):
    deadline = time.monotonic() + 60
    error = None
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except RuntimeError as exc:
            error = exc
        time.sleep(0.25)
    raise RuntimeError(f'Timed out waiting for {label}') from error


class Node:
    def __init__(self, container):
        self.container = container

    def execute(self, *args, timeout=120):
        return docker('exec', self.container, *args, timeout=timeout)

    def api(self, method, path, body=None, expected=200):
        # Read inside this private node so docker commands and saved diagnostics
        # never include the credential. Do not log successful Create/session JSON.
        script = ('IFS= read -r key < "$1"; shift; '
                  'printf "X-API-KEY: %s\\n" "$key" | curl -q -sS --noproxy "*" -H @- "$@"')
        args = ['-X', method, '-w', '\n%{http_code}', 'http://127.0.0.1:3000' + path]
        if body is not None:
            args += ['-H', 'Content-Type: application/json', '--data', json.dumps(body)]
        data, code = self.execute('sh', '-ec', script, 'api', STATE + '/api-key', *args,
                                  timeout=180).rsplit('\n', 1)
        require(int(code) == expected, f'{method} {path}: HTTP {code}, expected {expected}')
        return json.loads(data) if data and expected not in (204, 404) else None

    def guest_shell(self, sid, script, *args):
        # Issue the native single-use session inside the node so even a Docker
        # execution timeout cannot put its token into traceback arguments.
        launch = r'''key=$(cat /var/lib/node-infra/quickstart/api-key)
sid=$1
shift
session=$(printf 'X-API-KEY: %s\n' "$key" | curl -q --noproxy '*' -fsS -H @- \
    --json '{}' "http://127.0.0.1:3000/sandboxes/$sid/exec-sessions")
token=$(printf %s "$session" | jq -er .execAccessToken)
exec sandbox-ctl exec --proxy http://127.0.0.1:3001 \
    --proxy-header "E2b-Sandbox-Id: $sid" --proxy-header 'E2b-Sandbox-Service: exec' \
    --proxy-header "X-Access-Token: $token" -- /bin/sh -ec "$@"'''
        return self.execute('sh', '-ec', launch, 'exec', sid, script, 'guest', *args)


# The disk marker is independent of the random value in the sleeping process.
start = r'''printf %s "$1" > /ks-trial-marker
KS_RAM=$(cat /proc/sys/kernel/random/uuid) sleep 600 </dev/null >/dev/null 2>&1 &
printf %s "$!"'''
probe = r'''cat /proc/sys/kernel/random/boot_id
cat /ks-trial-marker; echo
if test -r /proc/$1/environ; then
 stat=$(cat "/proc/$1/stat")
 (set -- $stat; printf '%s\n' "${22}")
 tr '\000' '\n' </proc/$1/environ | while IFS= read -r line; do
   case "$line" in KS_RAM=*) printf '%s\n' "$line";; esac
 done
fi'''


def compare(node, template, memory):
    config = {'templateID': template, 'timeout': 600}
    sid = node.api('POST', '/sandboxes', config, 201)['sandboxID']
    path = '/sandboxes/' + sid
    try:
        wait_for('boot', lambda: node.api('GET', path)['state'] == 'running')
        marker = uuid.uuid4().hex
        pid = node.guest_shell(sid, start, marker)
        require(pid.isdecimal(), 'Missing worker PID')

        def read():
            return node.guest_shell(sid, probe, pid).splitlines()

        def ready():
            fields = read()
            return fields if len(fields) == 4 else None

        before = wait_for('worker', ready)
        boot, disk, ticks, token = before
        uuid.UUID(boot)
        require(disk == marker and ticks.isdigit(), 'Invalid worker or disk marker')
        require(token.startswith('KS_RAM=') and uuid.UUID(token[7:]).hex != marker,
                'Missing independent process marker')

        node.api('POST', path + '/pause', {'memory': memory}, 204)
        wait_for('pause', lambda: node.api('GET', path)['state'] == 'paused')
        node.api('POST', path + '/connect', {'memory': memory, 'timeout': 600})
        after = wait_for('guest response', read)
        require(after[1] == marker, 'File changed')
        if memory:
            require(before == after, 'Original process state was not restored')
        else:
            require(uuid.UUID(after[0]) != uuid.UUID(boot) and token not in after,
                    'Expected a cold boot without the old worker')
    finally:
        node.api('DELETE', path, expected=204)
        wait_for('deletion', lambda: node.api('GET', path, expected=404) is None)
    print('Memory + disk   kept   kept' if memory else 'Disk only       kept   gone')


def main():
    image = IMAGES.get(platform.machine())
    require(image, 'Use a native Linux x86_64 or ARM64 KVM host')
    require(docker('image', 'inspect', '--format', '{{.Id}}', image) == image,
            'Load the matching v0.4.0 node-infra Docker archive')
    # Docker assigns a fresh name and anonymous volume; never reuse a live node.
    cid = docker('create', '--tty', '--pull=never', '--privileged', '--cgroupns=private',
                 '--cpus=4', '--memory=6g', '--memory-swap=6g', '--tmpfs=/run',
                 '--tmpfs=/run/lock', '--tmpfs=/tmp:exec', '--stop-timeout=420',
                 '--network=none', '-v', '/var/lib/node-infra', image, 'quickstart')
    try:
        docker('start', cid)
        node = Node(cid)
        node.execute('node-infra-run', '--', '/bin/sh', '-ec', 'printf ready', timeout=270)
        template = node.execute('cat', STATE + '/template-id')
        print('Mode            File   Original process')
        for memory in (False, True):
            compare(node, template, memory)
    finally:
        try:
            docker('stop', cid, timeout=480)
        finally:
            docker('rm', '-f', '-v', cid)


if __name__ == '__main__':
    main()
