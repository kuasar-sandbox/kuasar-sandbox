#!/usr/bin/env python3
"""Regress capture/publication measurements without a VM or Store."""
from contextlib import nullcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import capture_publish as perf

TIMING = "capture: pause_ms=1 dump_ms=2 memory_resident=4096 frozen_ms=4\n"
CHUNKS = ("publish: overlay -> manifest://disk (stored=2 dedup=3)\n"
          "publish: sandbox -> manifest://env (stored=1 dedup=0)\n"
          "publish: snapshot -> manifest://memory (stored=5 dedup=7)\n")


class CapturePublishTests(unittest.TestCase):
    def test_complete_timing_and_chunk_totals(self):
        self.assertEqual(perf.capture_timing(TIMING), (1, 2, 4096, 4))
        self.assertEqual(perf.publication_chunks(CHUNKS), ((6, 3), (12, 7)))

    def test_incomplete_or_ambiguous_statistics_fail(self):
        for text in ("", TIMING * 2, TIMING.replace(" frozen_ms=4", ""),
                     TIMING.replace("resident=4096", "resident=bad")):
            with self.subTest(timing=text), self.assertRaises(ValueError):
                perf.capture_timing(text)
        for text in ("", CHUNKS.replace("snapshot", "memory"),
                     CHUNKS + CHUNKS.splitlines()[1] + "\n",
                     CHUNKS.replace("dedup=7", "dedup=bad"),
                     CHUNKS.replace("manifest://", "file://")):
            with self.subTest(chunks=text), self.assertRaises(ValueError):
                perf.publication_chunks(text)

    def test_interleaved_syscalls_count_only_successful_bytes(self):
        with TemporaryDirectory() as directory:
            trace = Path(directory) / "trace"
            trace.write_text("11 read(3</frozen/disk>, \"\", 8 <unfinished ...>\n"
                             "12 write(4<TCP:[127.0.0.1:1->127.0.0.1:2]>, \"\", 5) = 5\n"
                             "11 <... read resumed>) = 8\n"
                             "11 read(3</frozen/disk>, \"\", 8) = -1 EIO (Input/output error)\n")
            self.assertEqual(list(perf.syscall_bytes(trace)),
                             [(False, "TCP:[127.0.0.1:1->127.0.0.1:2]", 5),
                              (True, "/frozen/disk", 8)])

    def test_republication_reuses_the_exact_frozen_capture(self):
        with TemporaryDirectory() as directory:
            args = SimpleNamespace(directory=directory, reuse=True, owner_pid=42,
                                   binary="sandbox-ctl", sid="test", run_root="run",
                                   resume=True, manifest_config="store.yaml", label="first")
            calls = []
            def measure(command, output, log, trace=None):
                calls.append(command)
                if command[1] == "snapshot":
                    output.write_text(json.dumps({"snapshotRef": "file://memory"}))
                    log.write_text(TIMING)
                    (Path(directory) / "capture.strace").write_text("")
                    (Path(directory) / "frozen/memory").write_bytes(b"frozen")
                    return 10
                self.assertEqual(command[-1], "file://memory")
                output.write_text(json.dumps({"snapshotRef": "manifest://s", "sandboxRef": "manifest://e"}))
                log.write_text(CHUNKS)
                trace.write_text("")
                return 20
            with patch.object(perf, "trace_owner", return_value=nullcontext()) as trace_owner, \
                 patch.object(perf, "measure", side_effect=measure), \
                 patch.object(perf.shutil, "which", return_value="/usr/bin/strace"):
                first = perf.run(args)
                args.label = "repeat"
                second = perf.run(args)
            self.assertEqual([call[1] for call in calls], ["snapshot", "publish", "publish"])
            trace_owner.assert_called_once()
            self.assertEqual((first["capture_ms"], first["publish_ms"], first["total_ms"]), (10, 20, 30))
            self.assertEqual((second["capture_ms"], second["pause_ms"], second["total_ms"]), (0, 0, 20))
            self.assertFalse(first["frozen_input_reused"])
            self.assertTrue(second["frozen_input_reused"])
            self.assertEqual((first["sandbox_total"], first["snap_total"]), (6, 12))
            self.assertEqual(first["capture_artifact_bytes"], 6)


if __name__ == "__main__":
    unittest.main()
