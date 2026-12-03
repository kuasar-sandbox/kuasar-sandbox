#!/usr/bin/env python3
"""Measure one capture followed by publication, or republish the SAME frozen input.
I/O counts are successful Linux syscall bytes, not unique payload or disk-sector
bytes. Both the live capture owner and offline publisher are traced separately;
mmap loads are not syscalls and are excluded. Tracing overhead is included.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time

def measure(command, output, log, trace=None):
    started = time.monotonic_ns()
    if trace:
        command = ["strace", "-f", "-yy", "-s", "0", "-e",
                   "trace=read,pread64,readv,write,pwrite64,writev,sendto,sendmsg",
                   "-o", str(trace), *command]
    with output.open("w") as out, log.open("w") as err:
        subprocess.run(command, stdout=out, stderr=err, check=True)
    return (time.monotonic_ns() - started) / 1e6

TRACE_CALLS = "read,pread64,readv,write,pwrite64,writev,sendto,sendmsg"

@contextmanager
def trace_owner(pid, trace):
    if pid <= 0:
        raise ValueError("capture requires the exact live owner PID")
    with trace.with_suffix(".attach.log").open("w") as log:
        process = subprocess.Popen(["strace", "-f", "-yy", "-s", "0", "-e",
                                    "trace=" + TRACE_CALLS, "-p", str(pid), "-o", str(trace)], stderr=log)
        try:
            deadline = time.monotonic() + 10
            while True:
                status = Path(f"/proc/{pid}/status").read_text()
                tracer = re.search(r"^TracerPid:\s+(\d+)$", status, re.M)
                if tracer and int(tracer[1]) == process.pid:
                    break
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("could not trace capture owner; see " + str(log.name))
                time.sleep(.01)
            yield
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise RuntimeError("strace failed to detach from capture owner")

def syscall_bytes(trace):
    pattern = re.compile(r"(read|pread64|readv|write|pwrite64|writev|sendto|sendmsg)\(\d+<(.+?)>,.*?= (\d+)$")
    pending = {}
    with trace.open() as stream:
        for line in stream:
            line = line.rstrip()
            tid = line.split(None, 1)[0]
            if "<unfinished ...>" in line:
                pending[tid] = line.split("<unfinished ...>", 1)[0]
                continue
            if re.search(r"<\.\.\. \w+ resumed>", line):
                before = pending.pop(tid, "")
                line = before + re.split(r"<\.\.\. \w+ resumed>", line, maxsplit=1)[-1]
            match = pattern.search(line)
            if match:
                yield match[1] in ("read", "pread64", "readv"), match[2], int(match[3])

def capture_timing(text):
    rows = re.findall(r"^capture: pause_ms=(\d+) dump_ms=(\d+) memory_resident=(\d+) frozen_ms=(\d+)$", text, re.M)
    if len(rows) != 1:
        raise ValueError("paired sandbox-ctl must report exactly one complete capture timing")
    return tuple(map(int, rows[0]))


def publication_chunks(text):
    rows = []
    for line in text.splitlines():
        if not line.startswith("publish:"):
            continue
        match = re.fullmatch(r"publish: (\S+) -> manifest://[^\s]+ \(stored=(\d+) dedup=(\d+)\)", line)
        if not match:
            raise ValueError("malformed publication chunk statistics")
        rows.append((match[1], int(match[2]), int(match[3])))
    for role in ("sandbox", "snapshot"):
        if sum(row[0] == role for row in rows) != 1:
            raise ValueError("publication must report exactly one " + role)
    total = lambda selected: (sum(row[1] + row[2] for row in selected), sum(row[2] for row in selected))
    return total([row for row in rows if row[0] != "snapshot"]), total([row for row in rows if row[0] == "snapshot"])


def run(args):
    directory = Path(args.directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    source_dir = directory / "frozen"
    source_dir.mkdir(exist_ok=True)
    capture = directory / "capture.json"
    capture_log = directory / "capture.log"
    capture_ms = 0.0
    captured = not (args.reuse and capture.exists())
    capture_reads = capture_writes = 0
    if captured:
        owner_trace = directory / "capture.strace"
        with trace_owner(args.owner_pid, owner_trace):
            capture_ms = measure([args.binary, "snapshot", "--sandbox-id", args.sid,
                "--run-root", args.run_root, "--output", str(source_dir),
                "--resume=" + str(args.resume).lower(), "--json"], capture, capture_log)
        for reading, path, count in syscall_bytes(owner_trace):
            if reading and path.startswith(("/", "memfd:")) and not path.startswith(("/proc/", "/sys/", "/dev/")):
                capture_reads += count
            if not reading and path.startswith(str(source_dir) + "/"):
                capture_writes += count
    source = json.loads(capture.read_text())["snapshotRef"]
    result = directory / (args.label + ".publish.json")
    log = directory / (args.label + ".publish.log")
    trace = directory / (args.label + ".publish.strace")
    if not shutil.which("strace"):
        raise RuntimeError("strace is required for publication I/O measurements")
    publish_ms = measure([args.binary, "publish", "--manifest-config", args.manifest_config,
        "--source-dir", str(source_dir), "--json", source], result, log, trace)
    report = json.loads(result.read_text())
    pause_call_ms, _, memory_resident, frozen_ms = capture_timing(capture_log.read_text())
    stats = {"source_read_bytes": 0, "local_temporary_written_bytes": 0,
             "store_wire_written_bytes": 0, "network_received_bytes": 0}
    # -s 0 prevents plaintext buffers and credentials appearing in the trace.
    for reading, path, count in syscall_bytes(trace):
        network = path.startswith(("TCP:", "TCPv6:"))
        if reading and path.startswith(str(source_dir) + "/"):
            stats["source_read_bytes"] += count
        if reading and network:
            stats["network_received_bytes"] += count
        if not reading and network:
            stats["store_wire_written_bytes"] += count
        if not reading and path.startswith(("/tmp/", "/var/tmp/")) and not path.startswith(str(directory) + "/"):
            stats["local_temporary_written_bytes"] += count
    (et, ed), (st, sd) = publication_chunks(log.read_text())
    stats["publish_source_read_bytes"] = stats["source_read_bytes"]
    stats["source_read_bytes"] += capture_reads
    return {**stats, "capture_ms": capture_ms, "pause_ms": frozen_ms if captured else 0,
            "pause_call_ms": pause_call_ms if captured else 0,
            "publish_ms": publish_ms, "total_ms": capture_ms + publish_ms,
            "capture_source_read_bytes": capture_reads, "capture_file_written_bytes": capture_writes,
            "capture_artifact_bytes": sum(p.stat().st_size for p in source_dir.iterdir() if p.is_file() and not p.is_symlink()),
            "frozen_input_reused": not captured, "io_units": "successful syscall bytes; excludes mmap loads; strace overhead included",
            "snap_key": report["snapshotRef"].removeprefix("manifest://").split("@", 1)[0],
            "sandbox_key": report["sandboxRef"].removeprefix("manifest://").split("@", 1)[0],
            "snap_total": st, "snap_dedup": sd, "sandbox_total": et, "sandbox_dedup": ed,
            "memory_resident_bytes": memory_resident}

def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "sid", "run-root", "directory", "manifest-config", "label"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--owner-pid", required=True, type=int)
    p.add_argument("--reuse", action="store_true")
    p.add_argument("--resume", action="store_true")
    args = p.parse_args()
    print(json.dumps(run(args), sort_keys=True))

if __name__ == "__main__":
    main()
