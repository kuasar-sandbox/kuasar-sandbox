"""Density harness regressions, runnable without Docker or KVM."""
import os
from pathlib import Path
from string import Template
import subprocess
import tempfile
import unittest

from density_results import snapshot


SCRIPT = Path(__file__).with_name('density-perf.sh')
ADMIT = 'time=now level=INFO msg="admit 1234abcd sid=sb-perf-1 initial_budget=64"\n'
SUCCESS = ('workload done\n[sandbox-init][T+22ms] app exited code=0 signal=0 (restart=never)\n'
           '[sandbox-ctl] guest reports user app exited code=0\n')


class DensityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.daemon = self.work / 'daemon.log'
        self.daemon.write_text(ADMIT)

    def guest(self, index, log, status=0):
        (self.work / f'sb-perf-{index}.log').write_text(log)
        (self.work / f'sb-perf-{index}.exit').write_text(f'{status}\n')

    def test_current_controller_and_duplicate_guest_events(self):
        self.daemon.write_text(ADMIT * 2 + ADMIT.replace('admit ', 'settled ')
                               + ADMIT.replace('admit ', 'grant ') * 2)
        self.guest(1, SUCCESS)
        self.guest(2, 'admit rejected: stale file\n', 1)
        self.assertEqual(snapshot(self.work, 1, final=True), (1, 2, 1, 0, 0, 1, 0))

    def test_queue_cancellation_and_rejection_are_disjoint(self):
        self.daemon.write_text(ADMIT + 'event=admit_queue_canceled sandbox_id=sb-perf-2 reason=ttl_expired\n'
                               'event=admit_queue_dropped_long sandbox_id=sb-perf-3\n')
        self.guest(1, SUCCESS)
        self.guest(2, 'admit rejected (queue_canceled): queued admit canceled\n', 1)
        self.guest(3, 'admit rejected (exceeds_node_capacity): too large\n' * 2, 1)
        self.assertEqual(snapshot(self.work, 3, final=True), (1, 0, 0, 1, 1, 1, 0))

    def test_failure_or_missing_evidence_prevents_completion(self):
        for log, status in [
            ('', 0), ('workload done\n', 0), ('app exited code=0 signal=0\n', 0),
            (SUCCESS + 'app exited code=137 signal=9\n', 0),
            (SUCCESS.replace('signal=0', 'signal=9'), 0), (SUCCESS, 1),
            (SUCCESS + 'admit rejected: inconsistent\n', 1),
        ]:
            with self.subTest(log=log, status=status):
                self.guest(1, log, status)
                self.assertEqual(snapshot(self.work, 1, final=True)[-2:], (0, 1))
        self.daemon.write_text('')
        self.guest(1, SUCCESS)
        self.assertEqual(snapshot(self.work, 1, final=True)[-2:], (0, 1))

    def test_missing_log_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            snapshot(self.work, 1, final=True)

    def test_emitted_conductor_config(self):
        source = SCRIPT.read_text().split('cat > "$WORK/node-ctl.yaml" <<EOF\n', 1)[1].split('\nEOF', 1)[0]
        config = Template(source).substitute(
            WORK=str(self.work), RUN_ROOT='/run/dp.XY1234', CGROUP='/sys/fs/cgroup/dp.XY1234',
            BIN='/opt/bin', VMLINUX='/opt/bin/vmlinux', PHYS_MEM='16GiB', PHYS_CPU=8,
            HOST_RES_MEM='1GiB', HOST_RES_CPU=1, HIGH_FACTOR='0.85', LOW_FACTOR='0.70',
            EMERG_FACTOR='0.05', STARTUP_FACTOR='0.50', GRANT_PER_SEC_FACTOR='0.20',
            ADM_RATE=4, ADM_BURST=16, ADMIT_DEADLINE=30)
        self.assertIn('run_root: /run/dp.XY1234', config)
        for stale in ('mode: internal', 'audit_path:', 'state_path:', 'dampening:'):
            self.assertNotIn(stale, config)
        if binary := os.getenv('DENSITY_NODE_CTL'):
            path = self.work / 'node-ctl.yaml'
            path.write_text(config)
            subprocess.run([binary, 'config', 'conductor', '--resolve', '--config', path],
                           check=True, stdout=subprocess.DEVNULL)
