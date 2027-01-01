#!/usr/bin/env python3
"""Opt in to one test-only K3s node per Kubernetes Workbench system instance."""
import argparse
from datetime import datetime
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

ASSETS = Path('/opt/workbench/kubernetes')
STATE = Path('/var/lib/workbench-k3s')
PROFILE = STATE / 'node.json'
TOKEN = STATE / 'agent-token'
K3S = '/usr/local/bin/k3s'
DUMMY = 'wbk3s0'
DUMMY_IP = '10.239.32.2'
PODS = '10.240.0.0/16'
SERVICES = '10.241.0.0/16'
SYSCTLS = {'vm/overcommit_memory': '1', 'kernel/panic': '10'}
GIB = 1024**3


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(*args, timeout=60):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()


def mounted(path):
    return subprocess.run(['mountpoint', '-q', str(path)], timeout=10).returncode == 0


def check_environment():
    require(os.geteuid() == 0 and Path('/.dockerenv').exists()
            and Path('/usr/local/sbin/workbench-system').exists()
            and Path('/proc/1/comm').read_text().strip() == 'systemd'
            and mounted(STATE), 'run inside a system Workbench started with --kubernetes')
    require(os.statvfs('/proc/sys').f_flag & os.ST_RDONLY, 'expected read-only host sysctls')


def budgets(cpu_max, memory_max, host_cpus, host_kib):
    # Kubelet sees physical machine capacity even inside the Docker cgroup.
    quota, period = cpu_max.split()
    require(quota != 'max' and memory_max != 'max', 'set CPU and RAM limits on the outer instance')
    cpus = min(host_cpus, int(quota) // int(period)) - 1
    kib = min(host_kib, int(memory_max) // 1024) - 2 * GIB // 1024
    require(cpus > 0 and kib > 0, 'allow more than 1 CPU and 2 GiB for each K3s instance')
    return cpus, kib, f'system-reserved=cpu={host_cpus - cpus},memory={host_kib - kib}Ki'


def resources():
    cgroup = Path('/sys/fs/cgroup')
    mem = Path('/proc/meminfo').read_text().splitlines()[0]
    return budgets((cgroup / 'cpu.max').read_text().strip(), (cgroup / 'memory.max').read_text().strip(),
                   os.cpu_count(), int(mem.split()[1]))


def verify_budget(allocatable):
    cpus, kib, _ = resources()
    cpu = allocatable['cpu']
    millis = int(cpu[:-1]) if cpu.endswith('m') else int(cpu) * 1000
    memory = re.fullmatch(r'(\d+)([KMGT]i)?', allocatable['memory'])
    units = {None: 1, 'Ki': 1024, 'Mi': 1024**2, 'Gi': GIB, 'Ti': GIB * 1024}
    require(0 < millis <= cpus * 1000 and memory and 0 < int(memory[1]) * units[memory[2]] <= kib * 1024,
            f'node allocatable outside Workbench budget: {allocatable}')


def private_sysctls(allowed, prepare=False):
    for key, expected in SYSCTLS.items():
        path = Path('/proc/sys') / key
        value = path.read_text().strip()
        if value == expected:
            continue
        require(allowed, f'{key}={value}, kubelet expects {expected}. '
                'Use --private-sysctls only for tests that tolerate the actual host setting.')
        print(f'K3s will see a private copy of {key}. The host retains {value}.', file=sys.stderr)
        if prepare and not mounted(path):
            # Never write through /proc/sys. Bind a regular file in the instance's /run.
            copy = Path('/run') / ('workbench-' + path.name)
            copy.write_text(value + '\n')
            command('mount', '--bind', copy, path)


def address(interface):
    if interface == DUMMY:
        return DUMMY_IP
    entries = json.loads(command('ip', '-j', '-4', 'address', 'show', 'dev', interface))
    ips = [a['local'] for dev in entries for a in dev['addr_info'] if a['scope'] == 'global']
    require(len(ips) == 1, 'expected one IPv4 address on the shared bridge interface')
    return ips[0]


def profile(args):
    require(re.fullmatch('[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?', args.name), 'invalid Kubernetes node name')
    ip = address(args.interface)
    for network in (PODS, SERVICES):
        require(ipaddress.ip_address(ip) not in ipaddress.ip_network(network), f'node network overlaps {network}')
    require(ip != args.server, 'agent must join a different node')
    return dict(role=args.command, name=args.name, ip=ip, interface=args.interface,
                server=args.server, private_sysctls=args.private_sysctls)


def configuration(node, reservation):
    data = {
        'node-name': node['name'], 'node-ip': node['ip'], 'flannel-iface': node['interface'],
        'resolv-conf': str(STATE / 'resolv.conf'), 'kube-proxy-arg': ['conntrack-max-per-core=0'],
        'kubelet-arg': ['fail-swap-on=false', 'serialize-image-pulls=true', reservation],
    }
    if node['role'] == 'server':
        data.update({'disable': ['traefik', 'servicelb', 'metrics-server'], 'agent-token-file': str(TOKEN),
                     'default-local-storage-path': '/var/lib/wb-local', 'flannel-backend': 'vxlan',
                     'cluster-cidr': PODS, 'service-cidr': SERVICES})
    else:
        data.update({'server': f"https://{node['server']}:6443", 'token-file': str(TOKEN)})
    return data


def prepare(node):
    """Repeat the namespace setup on every service start, including Docker restart."""
    _, _, reservation = resources()
    interface = node['interface']
    if interface == DUMMY and not (Path('/sys/class/net') / DUMMY).exists():
        require(not command('ip', '-4', 'route', 'show', 'default'),
                'use --interface eth0 for a bridged instance')
        command('ip', 'link', 'add', DUMMY, 'type', 'dummy')
        command('ip', 'addr', 'add', DUMMY_IP + '/24', 'dev', DUMMY)
        command('ip', 'link', 'set', DUMMY, 'up')
    require(address(interface) == node['ip'], 'node address changed, recreate the test instance')
    if not command('ip', '-4', 'route', 'show', 'default'):
        command('ip', 'route', 'add', 'default', 'dev', interface)
    for name in ('rancher', 'kubelet', 'wb-local', 'cni'):
        source, target = STATE / name, Path('/var/lib') / name
        source.mkdir(exist_ok=True)
        target.mkdir(exist_ok=True)
        if not mounted(target):
            command('mount', '--bind', source, target)
        require(source.samefile(target), f'foreign mount at {target}')
        if name != 'cni':
            command('mount', '--make-rshared', target)
    images = Path('/var/lib/rancher/k3s/agent/images')
    images.mkdir(parents=True, exist_ok=True)
    image = ASSETS / 'k3s-airgap-images-amd64.tar.gz'
    link(image, images / image.name)
    private_sysctls(node['private_sysctls'], prepare=True)
    (STATE / 'resolv.conf').write_text('nameserver 192.0.2.53\n')
    (STATE / 'config.yaml').write_text(json.dumps(configuration(node, reservation)) + '\n')


def link(source, target):
    require(source.is_file(), f'missing asset {source}')
    if not target.is_symlink() and not target.exists():
        target.symlink_to(source)
    require(target.is_symlink() and target.readlink() == source, f'foreign path {target}')


def service(node):
    return 'k3s.service' if node['role'] == 'server' else 'k3s-agent.service'


def start(node, token_file):
    resources()
    private_sysctls(node['private_sysctls'])
    unit = Path('/etc/systemd/system') / service(node)
    if PROFILE.exists():
        require(json.loads(PROFILE.read_text()) == node, 'node configuration changed, use a fresh instance')
        require(TOKEN.is_file(), 'missing saved agent token')
        if token_file:
            require(TOKEN.read_bytes() == token_file.read_bytes(), 'agent token changed, use a fresh instance')
    else:
        require(not unit.exists() and not unit.is_symlink(), f'foreign service {unit}')
        if node['role'] == 'agent':
            require(token_file, '--token-file is required on first join')
            token = token_file.read_bytes()
            require(token.strip(), 'empty agent token')
        else:
            token = (secrets.token_hex(32) + '\n').encode()
        with TOKEN.open('xb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(token)
        PROFILE.write_text(json.dumps(node) + '\n')
    link(ASSETS / 'k3s', Path(K3S))
    link(ASSETS / 'k3s', Path('/usr/local/bin/kubectl'))
    definition = f"""[Unit]
After=network.target

[Service]
Type=exec
ExecStartPre=/usr/bin/python3 -B {ASSETS}/run.py prepare
ExecStart={K3S} {node['role']} --config={STATE}/config.yaml
KillMode=control-group
Delegate=yes
LimitNOFILE=1048576
TasksMax=infinity

[Install]
WantedBy=multi-user.target
"""
    if unit.exists() or unit.is_symlink():
        require(not unit.is_symlink() and unit.read_text() == definition, f'foreign service {unit}')
    else:
        unit.write_text(definition)
    command('systemctl', 'daemon-reload')
    command('systemctl', 'enable', '--now', service(node))


def wait_for(node, *args, ready=None):
    deadline = time.monotonic() + 180
    while True:
        state = command('systemctl', 'show', '--property=ActiveState', '--value', service(node))
        require(state in ('activating', 'active'), f"check journalctl -u {service(node)}, state={state}")
        result = subprocess.run(args, capture_output=True, text=True, timeout=30)
        if result.returncode == 0 and (ready is None or ready(result.stdout)):
            return result.stdout
        if time.monotonic() >= deadline:
            raise TimeoutError(f'waiting for {args}: {result.stderr.strip()}')
        time.sleep(1)


def traefik(install):
    source = json.loads((ASSETS / 'sources.json').read_text())['traefik']
    tag, digest = source['reference'], source['index']
    pin = tag.rsplit(':', 1)[0] + '@' + digest
    if install:
        command(K3S, 'ctr', 'images', 'import', '--platform', 'linux/amd64', '--digests',
                ASSETS / 'traefik-index.oci.tar', timeout=180)
    rows = [line.split() for line in command(K3S, 'ctr', 'images', 'ls').splitlines()]
    images = {fields[0]: fields[2] for fields in rows if len(fields) >= 3}
    require(images.get(tag) == digest, 'unexpected Traefik image index')
    require(images.get(pin, digest) == digest, 'conflicting Traefik digest alias')
    if install and pin not in images:
        command(K3S, 'ctr', 'images', 'tag', tag, pin)
    require(pin in command(K3S, 'crictl', 'inspecti', pin), 'missing Traefik CRI digest')


def fresh_lease(raw):
    # A previous Ready condition can outlive a killed kubelet. The node and
    # its Workbench storage share a clock. prepare() rewrites the config on boot.
    renewal = json.loads(raw)['spec'].get('renewTime')
    return renewal and datetime.fromisoformat(renewal.replace('Z', '+00:00')).timestamp() > (
        STATE / 'config.yaml').stat().st_mtime


def check(node, install=False):
    server = node['role'] == 'server'
    config = '/etc/rancher/k3s/k3s.yaml' if server else '/var/lib/rancher/k3s/agent/kubelet.kubeconfig'
    kubectl = [K3S, 'kubectl', '--kubeconfig', config]
    target = 'node/' + node['name']

    def ready(raw):
        status = json.loads(raw)['status']
        return (any(c['type'] == 'Ready' and c['status'] == 'True' for c in status.get('conditions', []))
                and any(a['type'] == 'InternalIP' and a['address'] == node['ip'] for a in status.get('addresses', [])))

    # An agent uses its kubelet identity, which can GET its own Lease and Node.
    wait_for(node, *kubectl, '-n', 'kube-node-lease', 'get', 'lease/' + node['name'],
             '-o', 'json', '--request-timeout=15s', ready=fresh_lease)
    raw = wait_for(node, *kubectl, 'get', target, '-o', 'json', '--request-timeout=15s', ready=ready)
    allocatable = json.loads(raw)['status']['allocatable']
    verify_budget(allocatable)
    wait_for(node, K3S, 'crictl', 'info')
    traefik(install)
    if server:
        for name in ('coredns', 'local-path-provisioner'):
            deployment = 'deployment/' + name
            wait_for(node, *kubectl, '-n', 'kube-system', 'get', deployment)
            command(*kubectl, '-n', 'kube-system', 'rollout', 'status', deployment, '--timeout=180s', timeout=200)
        if install:
            command(*kubectl, 'apply', '--server-side', '-f', ASSETS / 'standard-install.yaml')
        command(*kubectl, 'wait', '--for=condition=Established', 'crd/httproutes.gateway.networking.k8s.io')
    print(json.dumps({'name': node['name'], 'address': node['ip'], 'allocatable': allocatable}, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for role in ('server', 'agent'):
        action = sub.add_parser(role)
        action.add_argument('--name', required=True)
        action.add_argument('--interface', choices=['eth0'], default=DUMMY if role == 'server' else 'eth0')
        action.add_argument('--private-sysctls', action='store_true',
                            help='absorb kubelet writes to overcommit_memory and panic in private test files')
        if role == 'agent':
            action.add_argument('--server', type=ipaddress.IPv4Address, required=True)
            action.add_argument('--token-file', type=Path)
    for action in ('check', 'stop', 'prepare'):
        sub.add_parser(action)
    args = parser.parse_args()
    check_environment()
    if args.command in ('server', 'agent'):
        args.server = str(args.server) if args.command == 'agent' else None
        node = profile(args)
        start(node, getattr(args, 'token_file', None))
        check(node, install=True)
    else:
        node = json.loads(PROFILE.read_text())
        if args.command == 'prepare':
            prepare(node)
        elif args.command == 'stop':
            command('systemctl', 'disable', '--now', service(node), timeout=120)
        else:
            check(node)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError, TimeoutError) as error:
        sys.exit(f'workbench K3s: {error}')
