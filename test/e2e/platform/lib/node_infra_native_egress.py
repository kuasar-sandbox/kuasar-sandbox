"""Exercise the delivered native Egress service through the node deployment."""
import json
from pathlib import Path

from node_infra import command, require, wait_for, write_json
from node_infra_egress import ExternalEgress


def write_policy(path, value):
    path.write_text('# Egress YAML configuration\n'+''.join(key+': '+json.dumps(item)+'\n' for key,item in value.items()))


def configure_native(node, provider):
    node.netns_inputs['egress'] = Path('/run/netns') / provider.name
    config = node.config / 'connector-egress'
    config.mkdir()
    node.extra_mounts.append((config, '/etc/connector-egress'))
    area = {'vni': 100, 'pools': [{'name': 'public', 'interface': 'out0', 'next_hop': '192.0.2.1', 'addresses': ['192.0.2.2'],
                                'max_connections': 1024}],
            'acl': [{'destination': '192.0.2.1/32', 'protocol': 'any', 'action': 'allow'}],
            'routes': [{'destination': '0.0.0.0/0', 'pool': 'public'}]}
    outside = {'name': 'out0', 'address': '192.0.2.2/30', 'mtu': 1500}
    if provider.shared:
        area['pools'] = [{'name': 'public', 'interface': 'out0', 'max_connections': 64}]
        outside = {'name': 'out0', 'snat_ports': ['40000-40063']}
    write_policy(config / 'area.yaml', area)
    gateway = {
        'name': 'local', 'runtime_dir': '/run/connector-egress/local',
        'interfaces': [{'name': 'egress-rx', 'address': '198.18.0.1/24', 'mtu': 9000},
                       outside],
        'attachments': [{'name': 'sw0', 'interface': 'egress-rx', 'peer': ['198.18.0.2'],
                         'locator': 'port', 'inner_mtu': 1500}],
        'area_files': ['area.yaml']}
    write_policy(config / 'gateway.yaml', gateway)
    write_json(config / 'link.json', {
        'name': 'local', 'owner_netns': '', 'gateway_netns': 'egress',
        'switch_netns': 'sw0-switch', 'switch': 'sw0', 'transit': 'egress-tx',
        'gateway': 'egress-rx', 'mtu': 9000,
        'state_dir': '/run/node-infra/recovery/egress-link',
        'gateway_runtime_dir': '/run/connector-egress/local'})
    write_json(node.config / 'connector-vswitch/conf.d/95-native-egress.yaml', {
        'transit_dev': 'egress-tx', 'transit_dev_addr': '198.18.0.2/24:198.18.0.1',
        'transit_dev_mtu': 'auto', 'generation_bits': 4,
        'geneve_encap_eth': True, 'geneve_locator': 'port', 'geneve_port_base': 50000})
    return config, area, gateway


def native_case(fixture, node_type):
    provider = ExternalEgress(fixture, native=True)
    node = None
    clean = False
    try:
        node = node_type(fixture, 0, bridge=True)
        config, area, gateway = configure_native(node, provider)
        sender_file = node.config / 'connector-vswitch/conf.d/95-native-egress.yaml'
        sender = json.loads(sender_file.read_text())
        # A static sender at .3 must not start against the .2-only receiver.
        write_json(sender_file, dict(sender, transit_dev_addr='198.18.0.3/24:198.18.0.1'))
        node.start(failure='node-infra-network.service')
        log = node.execute('journalctl', '-u', 'node-infra-network.service', '--no-pager').stdout
        require('no compatible attachment' in log, 'startup failed for an unexpected reason: ' + log)
        node.stop()
        provider.unchanged('static-receiver-mismatch')
        write_json(sender_file, sender)
        # Use the existing sandbox's Geneve metadata contract, without a new
        # gateway lifecycle interface. The gateway observes its first packet.
        node.start()
        guest = node.create(native_gateway='198.18.0.1')
        provider.traffic(node, guest)
        runtime = '/run/connector-egress/local/status.json'
        def status():
            return json.loads(node.execute('cat', runtime).stdout)
        def links():
            return json.loads(node.execute('/opt/node-infra/bin/connector-ctl', 'egress', 'link', 'check',
                                           '--config', '/etc/connector-egress/link.json').stdout)
        pair = json.loads(command('ip', '-n', provider.name, '-j', 'link', 'show', 'egress-rx').stdout)[0]
        initial = status()
        require(initial['configuration_generation'] > 0 and links()['pair_valid'], 'native gateway was not ready')
        lease = initial['local_receiver_lease']
        require(not lease.get('error') and lease['address'] == '198.18.0.2/24' and lease['next_hop'] == '198.18.0.1',
                'gateway did not confirm the static switch address')
        command('ip', '-n', provider.name, 'link', 'set', 'out0', 'mtu', '1490')
        wait_for('gateway disables invalid Pool interface', lambda: status()['disabled_interfaces'].get('out0'))
        # AF_PACKET admin-down also brings its Linux device down. Restore
        # the provider-owned link explicitly before controlled service recovery.
        command('ip', '-n', provider.name, 'link', 'set', 'out0', 'mtu', '1500', 'up')
        require(not node.status()['ready'], 'restored Linux link hid a disabled native interface')
        node.execute('systemctl', 'restart', 'connector-egress.service')
        wait_for('controlled gateway recovery', lambda: node.status()['ready'])
        node.execute('bash', '-euc', r'''
            tool=/usr/libexec/node-infra/node-infra-runtime
            link=/run/node-infra/recovery/egress-link.json
            before=$(stat -c '%i:%y:%z:%s' "$link")
            for round in 1 2 3; do
                "$tool" check &
                pid=$!
                "$tool" health
                wait "$pid"
            done
            [[ $(stat -c '%i:%y:%z:%s' "$link") == "$before" ]]
        ''')
        print('PASS: concurrent Egress checks leave the deployment input unchanged', flush=True)
        provider.traffic(node, guest)
        initial = status()
        unit = 'connector-egress.service'
        changed = dict(gateway['attachments'][0], peer=['198.18.0.3'])
        try:
            write_json(sender_file, dict(sender, transit_dev_addr='198.18.0.3/24:198.18.0.1'))
            write_policy(config / 'gateway.yaml', dict(gateway, attachments=[changed]))
            check = node.execute('/usr/libexec/node-infra/node-infra-runtime', 'check', check=False)
            require(check.returncode != 0 and 'retained transit address' in check.stderr,
                    'candidate files hid the address of the running switch')
        finally:
            write_json(sender_file, sender)
            write_policy(config / 'gateway.yaml', gateway)
        provider.traffic(node, guest)
        write_policy(config / 'gateway.yaml', dict(gateway, attachments=[]))
        try:
            rejected = node.execute('systemctl', 'reload', unit, check=False)
            require(rejected.returncode != 0, 'local pair accepted removal of its last attachment')
            provider.traffic(node, guest)
            current = status()
            require(current['pid'] == initial['pid'] and
                    current['configuration_generation'] == initial['configuration_generation'],
                    'refused receiver update changed the running configuration')
        finally:
            write_policy(config / 'gateway.yaml', gateway)
        print('PASS: rejected last receiver removal preserves the local generation and guest traffic', flush=True)
        area['pools'][0]['max_connections'] = 2048
        write_policy(config / 'area.yaml', area)
        node.execute('systemctl', 'reload', 'connector-egress.service')
        wait_for('Area-file SIGHUP reload', lambda: status()['configuration_generation'] > initial['configuration_generation'])
        require(status()['pid'] == initial['pid'], 'reload replaced the gateway process')
        provider.traffic(node, guest)
        node.execute('systemctl', 'restart', 'connector-egress.service')
        wait_for('native gateway restart readiness', lambda: node.status()['ready'])
        require(status()['pid'] != initial['pid'], 'gateway restart did not replace its process')
        provider.traffic(node, guest)
        actual = json.loads(command('ip', '-n', provider.name, '-j', 'link', 'show', 'egress-rx').stdout)[0]
        require(actual['ifindex'] == pair['ifindex'] and actual['address'] == pair['address'],
                'gateway process restart replaced the shared pair')
        node.api('DELETE', '/sandboxes/' + guest['sandboxID'], expected=204)
        new_guest = node.create(native_gateway='198.18.0.1')
        provider.traffic(node, new_guest)
        write_json(fixture.output / 'native-egress.json', {
            'traffic': 'TCP/UDP SNAT and return passed', 'reload': 'Area file without process replacement',
            'restart': 'shared link retained; new traffic entered automatically',
            'sandbox_reuse': 'automatic entry without gateway registration', 'status': status(), 'link': links()})
        node.stop()
        provider.unchanged('native-stop')
        node.remove()
        clean = True
    finally:
        if node is not None:
            node.remove()
        if clean:
            provider.close()


def shared_case(fixture, node_type):
    """Run the managed local pair against an externally owned Linux SNAT uplink."""
    provider = ExternalEgress(fixture, native=True, shared=True)
    node = None
    try:
        node = node_type(fixture, 0, transit=False)
        config, _, gateway = configure_native(node, provider)
        # The cleanup helper has no data volume. A private subdirectory
        # must work in both views for each retained generation.
        gateway['runtime_dir'] = '/var/lib/node-infra/gw'
        write_policy(config / 'gateway.yaml', gateway)
        # The native decoder accepts a single case variant. Service startup
        # must consume the validated record, including on a gateway restart.
        path = config / 'link.json'
        link = json.loads(path.read_text())
        link['gateway_runtime_dir'] = gateway['runtime_dir']
        link['Gateway_NetNS'] = link.pop('gateway_netns')
        write_json(path, link)
        generations = []
        for cycle in range(2):
            node.start()
            guest = node.create(native_gateway='198.18.0.1')
            provider.traffic(node, guest, f'shared-{cycle}-new')
            if cycle == 0:
                node.write_marker(guest)
                for memory in (False, True):
                    node.assert_restored(guest, memory=memory)
                    provider.traffic(node, guest, 'shared-memory' if memory else 'shared-cold')
                node.execute('systemctl', 'restart', 'connector-egress.service')
                wait_for('same shared gateway recovers', lambda: node.status()['ready'])
                provider.traffic(node, guest, 'shared-restart')
                # Drop carrier only, leaving the borrowed interface UP and
                # the private receiver untouched throughout the outage.
                before = provider.snapshot_plane(provider.name)['filters']
                target = ['ip', '-n', provider.target, 'link', 'set', 'target0']
                command(*target, 'down')
                try:
                    wait_for('shared Pool carrier down', lambda: not node.status()['ready'])
                    link = json.loads(command('ip', '-n', provider.name, '-j', 'link', 'show', 'out0').stdout)[0]
                    require('UP' in link['flags'] and 'LOWER_UP' not in link['flags'], 'uplink mismatch during outage')
                finally:
                    command(*target, 'up')
                wait_for('shared Pool carrier recovers', lambda: node.status()['ready'])
                require(provider.snapshot_plane(provider.name)['filters'] == before, 'carrier change replaced TC')
                provider.traffic(node, guest, 'shared-carrier-restored')
            recovery = node.data / 'recovery'
            record = json.loads((recovery / 'connector.json').read_text())
            require(record['schema'] == 3 and record['egress']['shared_interfaces'] == ['out0'],
                    'missing shared Egress deployment identity')
            require(record['egress']['link']['gateway_netns'] == 'egress',
                    'missing canonical gateway namespace')
            generation = record['generation']
            require(generation not in generations, 'reused a recovery generation')
            generations.append(generation)
            journal = recovery / f'egress-{generation}.json'
            saved = json.loads(journal.read_text())
            require(saved['Owners'][0]['Namespace'] == provider.before[provider.name]['inode']
                    and len(saved['Bindings']) == 1, 'gateway state missing from recovery')
            binding = saved['Bindings'][0]
            live = provider.snapshot_plane(provider.name)
            require(any(f['kind'] == 'bpf' and f['id'] == binding['Filter']
                        and f['pref'] == binding['FilterPriority'] for f in live['filters']),
                    'retained filter does not match live provider ingress')
            write_json(fixture.output / f'shared-live-{cycle}.json', live)
            if cycle == 1:
                command('ip', '-n', provider.name, 'link', 'set', 'out0', 'down')
            try:
                # RetainedDockerNode.stop invokes host recovery twice.
                node.stop(hard=True)
                if cycle == 1:
                    restored = provider.snapshot_plane(provider.name)
                    out = next(link for link in restored['links'] if link['ifname'] == 'out0')
                    require('UP' not in out['flags'] and out['ifindex'] == binding['Main']['Index'] and
                            restored['filters'] == provider.before[provider.name]['filters'],
                            'recovery changed the DOWN provider or left an owned hook')
            finally:
                if cycle == 1:
                    command('ip', '-n', provider.name, 'link', 'set', 'out0', 'up')
                    provider.wait_original_uplink()
            require(not journal.exists(), 'gateway journal remains after external recovery')
            provider.unchanged(f'shared-kill-{cycle}')

        node.start()
        unit = 'connector-egress.service'
        node.execute('systemctl', 'stop', unit)
        # Preserve the original veth so that cleanup can verify it afterwards.
        def ip(*args):
            return command('ip', '-n', provider.name, *args)
        original = json.loads(ip('-j', 'link', 'show', 'out0').stdout)[0]
        ip('link', 'set', 'out0', 'down')
        ip('link', 'set', 'out0', 'name', 'old-out0')
        try:
            ip('link', 'add', 'out0', 'address', original['address'], 'type', 'dummy')
            ip('addr', 'add', '192.0.2.2/30', 'dev', 'out0')
            ip('link', 'set', 'out0', 'up')
            replacement = json.loads(ip('-j', 'link', 'show', 'out0').stdout)[0]
            require(replacement['ifindex'] != original['ifindex'], 'replacement reused ifindex')
            node.execute('systemctl', 'start', unit, check=False)
            def refused():
                log = node.execute('journalctl', '-u', unit, '--no-pager', '-o', 'cat').stdout
                return 'shared gateway out0 identity changed' in log
            wait_for('reject automatic adoption of replacement', refused, timeout=30)
            require(not node.status()['ready'], 'replacement was admitted')
            node.execute('systemctl', 'stop', unit, check=False)
            hooks = command('ip', 'netns', 'exec', provider.name, 'tc', '-j', 'filter',
                            'show', 'dev', 'out0', 'ingress').stdout
            require(not json.loads(hooks), 'replacement acquired a TC filter')
        finally:
            # Only remove the dummy created in this fixture.
            if 'replacement' in locals():
                current = json.loads(ip('-j', 'link', 'show', 'out0').stdout)[0]
                require(current['ifindex'] == replacement['ifindex'], 'test replacement changed')
                ip('link', 'del', 'out0')
            ip('link', 'set', 'old-out0', 'name', 'out0')
            ip('link', 'set', 'out0', 'up')
        provider.wait_original_uplink()
        node.execute('systemctl', 'reset-failed', unit, check=False)
        node.execute('systemctl', 'start', unit)
        wait_for('original shared uplink resumes', lambda: node.status()['ready'])
        node.stop()
        provider.unchanged('shared-stop')
        write_json(fixture.output / 'native-shared-egress.json',
                   {'generations': generations, 'rejected_ifindex': replacement['ifindex'],
                    'original_ifindex': original['ifindex']})
    finally:
        if node is not None:
            node.remove()
        provider.close()
