#!/usr/bin/env python3
"""Verify retained stock OpenCode server and session state on the v0.4.0 Demo."""

import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import shlex
import time
from importlib.metadata import version
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from e2b import Sandbox

DOMAIN = "sandboxes.demo.local"
PORT = 4096
ARCHIVE = Path(__file__).with_name("opencode.tar.gz")
DIGEST = "da3079ad0a80fa2c4c751ac5a14e1d6f7877f2529cbc417a039fe563e7171c60"
SIZE = 131118988
GUEST = "/tmp/ks-opencode"
TITLE = "Kuasar retained server trial"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def log(message):
    print(message, flush=True)


def command(sandbox, text, timeout=30):
    result = sandbox.commands.run(text, timeout=timeout)
    require(result.exit_code == 0, "Guest command failed")
    return result.stdout.strip()


def request(url, headers, method="GET", body=None, timeout=45):
    payload = None if body is None else json.dumps(body).encode()
    req = Request(url, headers=headers, method=method, data=payload)
    with urlopen(req, timeout=timeout) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def control(options, sid, method="GET", suffix="", body=None):
    path = "/sandboxes/" + quote(sid, safe="") + suffix
    return request(
        options["api_url"].rstrip("/") + path,
        {"X-API-KEY": options["api_key"], "Content-Type": "application/json"},
        method,
        body,
    )


def app(sid, token, password, path, method="GET", body=None):
    auth = base64.b64encode(("opencode:" + password).encode()).decode()
    return request(
        f"https://{PORT}-{sid}.{DOMAIN}" + path,
        {
            "X-Access-Token": token,
            "Authorization": "Basic " + auth,
            "Content-Type": "application/json",
        },
        method,
        body,
        timeout=15,
    )


def witness(sandbox):
    # The foreground server is exec'd from the shell which wrote this PID.
    code = (
        "from pathlib import Path; "
        "p=Path('/tmp/ks-opencode/pid').read_text().strip(); "
        "fields=Path('/proc/'+p+'/stat').read_text().rsplit(')',1)[1].split(); "
        "print(p+':'+fields[19]); "
        "print(Path('/proc/'+p+'/exe').resolve()); "
        "print(Path('/proc/sys/kernel/random/boot_id').read_text().strip()); "
        "print(Path('/tmp/ks-opencode/repo/marker').read_text().strip())"
    )
    return command(sandbox, "python3 -c " + shlex.quote(code)).splitlines()


def install(sandbox):
    command(sandbox, f"mkdir -m700 {GUEST}; cd {GUEST}; mkdir home repo bin")
    # The archive was downloaded on the host; no download or install service
    # is required in the Guest. Recheck its checksum after standard SDK upload.
    with ARCHIVE.open("rb") as source:
        for index in range(100):
            block = source.read(4 * 1024 * 1024)
            if not block:
                break
            sandbox.files.write(f"{GUEST}/part-{index:03d}", block)
        else:
            raise RuntimeError("Archive exceeds bounded size")
    shell = (
        f"set -eu; cd {GUEST}; cat part-* > opencode.tar.gz; "
        f"echo '{DIGEST}  opencode.tar.gz' | sha256sum -c; "
        "tar -xzf opencode.tar.gz -C bin"
    )
    command(sandbox, shell, timeout=90)
    exe = f"{GUEST}/bin/opencode"
    observed = command(
        sandbox, f"env -i HOME={GUEST}/home PATH=/usr/bin:/bin {exe} --version"
    )
    require(observed == "opencode v2.7.0", "Unexpected OpenCode version")
    log("Verified stock OpenCode v2.7.0")
    return exe


def cleanup(options, sid):
    require(Sandbox.kill(sid, **options), "Owned sandbox deletion not accepted")
    for _ in range(30):
        try:
            state = control(options, sid)
            require(state["sandboxID"] == sid, "Unexpected sandbox identity")
        except HTTPError as error:
            if error.code == 404:
                log("Cleanup: same sandbox ID HTTP 404")
                return
            raise
        time.sleep(0.5)
    raise RuntimeError("Owned sandbox still visible after deletion")


def main():
    require(version("e2b") == "2.25.1", "Use the release-matched E2B SDK")
    require(not os.getenv("KUASAR_GROUP"), "Only a standalone Demo is supported")
    require(os.environ["E2B_DOMAIN"] == DOMAIN, "Use the isolated Demo endpoint")
    require(
        os.environ["E2B_API_URL"] == f"https://api.{DOMAIN}",
        "Refusing a non-Demo endpoint",
    )
    require(ARCHIVE.stat().st_size == SIZE, "Incorrect archive size")
    with ARCHIVE.open("rb") as source:
        require(hashlib.file_digest(source, "sha256").hexdigest() == DIGEST,
                "Incorrect archive digest")

    options = {
        "api_url": os.environ["E2B_API_URL"],
        "api_key": os.environ["E2B_API_KEY"],
        "domain": DOMAIN,
    }
    sandbox = Sandbox.create(os.environ["TEMPLATE_ID"], timeout=900, **options)
    sid = sandbox.sandbox_id
    log("Created one task-owned sandbox")
    try:
        marker = secrets.token_hex(16)
        password = secrets.token_hex(32)
        exe = install(sandbox)
        sandbox.files.write(f"{GUEST}/repo/marker", marker + "\n")
        # Fresh HOME and environment; no model keys or existing configuration.
        # Listen only in the task-owned Guest, behind the Demo's scoped proxy.
        shell = (
            f"cd {GUEST}/repo && echo $$ > {GUEST}/pid && exec env -i "
            f"HOME={GUEST}/home XDG_CONFIG_HOME={GUEST}/home/config "
            f"XDG_DATA_HOME={GUEST}/home/data XDG_CACHE_HOME={GUEST}/home/cache "
            f"XDG_STATE_HOME={GUEST}/home/state PATH=/usr/bin:/bin "
            f"OPENCODE_PASSWORD={shlex.quote(password)} OPENCODE_DISABLE_AUTOUPDATE=true "
            f"{exe} serve --hostname 0.0.0.0 --port {PORT} >{GUEST}/server.log 2>&1"
        )
        handle = sandbox.commands.run("sh -c " + shlex.quote(shell), background=True, timeout=0)
        handle.disconnect()
        token = control(options, sid, "POST", "/connect", {})["forwardAccessToken"]
        for attempt in range(25):
            try:
                app(sid, token, password, "/api/info")
                break
            except Exception:
                if attempt == 24:
                    raise
                time.sleep(1)
        log("Authenticated HTTPS OpenCode API is ready")
        session = app(sid, token, password, "/api/session", "POST", {"title": TITLE})["data"]
        session_id = session["id"]
        path = "/api/session/" + quote(session_id, safe="")
        before = app(sid, token, password, path)["data"]
        require(before["id"] == session_id and before["title"] == TITLE, "Wrong session")
        require(before["location"]["directory"] == f"{GUEST}/repo", "Wrong workspace")
        first = witness(sandbox)
        require(
            len(first) == 4 and first[1] == exe and first[3] == marker,
            "Unexpected server identity or marker",
        )
        log("Created and read the session; captured server process and Guest identity")
        sandbox.pause()
        for _ in range(100):
            state = control(options, sid)
            require(state["sandboxID"] == sid, "Unexpected sandbox identity")
            if state["state"] == "paused":
                break
            time.sleep(0.3)
        else:
            raise RuntimeError("Pause did not reach confirmed paused state")
        log("Paused state confirmed")

        sandbox = Sandbox.connect(sid, **options)
        require(sandbox.sandbox_id == sid and witness(sandbox) == first,
                "Sandbox, Guest, server process or marker changed")
        # New HTTP connection and current scoped token; no retained client socket.
        token = control(options, sid, "POST", "/connect", {})["forwardAccessToken"]
        after = app(sid, token, password, path)["data"]
        require(after["id"] == session_id and after["title"] == TITLE
                and after["location"] == before["location"], "Session changed")
        require(witness(sandbox) == first, "Server process or marker changed")
        log("OPENCODE SERVER WITNESS PASS: same sandbox, boot, server PID/start time, "
            "session ID and workspace marker; no model inference")
    finally:
        cleanup(options, sid)


if __name__ == "__main__":
    main()
