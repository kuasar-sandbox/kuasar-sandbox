"""Read one density run. Each client has exactly one terminal outcome."""
from pathlib import Path
import re
import sys


CONTROLLER = re.compile(r'\bmsg="(admit|grant|settled) \S+ sid=(sb-perf-\d+) ')
REJECT = re.compile(r'^admit rejected(?: \(([^)]*)\))?:', re.MULTILINE)
APP_EXIT = re.compile(r'\bapp exited code=(-?\d+)(?: signal=(\d+))?')


def snapshot(work, count, final=False):
    admitted, settled = set(), set()
    grants = rejected = canceled = completed = failed = 0
    clients = {f'sb-perf-{i}' for i in range(1, count + 1)}
    with (work / 'daemon.log').open(errors='replace') as daemon:
        for line in daemon:
            match = CONTROLLER.search(line)
            if not match or match[2] not in clients:
                continue
            event, sid = match.groups()
            if event == 'admit':
                admitted.add(sid)
            elif event == 'settled':
                settled.add(sid)
            else:
                grants += 1

    for sid in sorted(clients):
        log = (work / f'{sid}.log').read_text(errors='replace')
        # The daemon may also report the same rejection/cancellation.
        refusal = REJECT.search(log)
        exits = APP_EXIT.findall(log)
        status = (work / f'{sid}.exit').read_text().strip() if final else None
        if refusal and sid not in admitted and not exits and status in (None, '1'):
            if refusal[1] == 'queue_canceled':
                canceled += 1
            else:
                rejected += 1
            continue
        # sandbox-init and sandbox-ctl can both report the same exit.
        if (not refusal and sid in admitted and exits
                and all(code == '0' and sig in ('', '0') for code, sig in exits)
                and re.search(r'^workload done$', log, re.MULTILINE)):
            if status in (None, '0'):
                completed += 1
                continue
        if final:
            print(f'{sid}: failed or incomplete workload, see {sid}.log', file=sys.stderr)
            failed += 1

    return len(admitted), grants, len(settled), rejected, canceled, completed, failed


if __name__ == '__main__':
    print(*snapshot(Path(sys.argv[1]), int(sys.argv[2]), '--final' in sys.argv))
