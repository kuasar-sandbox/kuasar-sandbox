#!/usr/bin/env python3
"""Map only the isolated Demo's SDK and application port names inside Workbench."""
import os
from pathlib import Path
import re
import runpy
import socket

domain = os.environ["E2B_DOMAIN"]
if domain != "sandboxes.demo.local" or os.environ["E2B_API_URL"] != "https://api.sandboxes.demo.local":
    raise RuntimeError("Refusing a non-Demo endpoint")
matcher = re.compile(r"^(?:49983|49999|4096)-[a-z0-9-]+\." + re.escape(domain) + r"$")
original = socket.getaddrinfo


def resolve(host, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    if isinstance(name, str) and matcher.fullmatch(name):
        host = "127.0.0.2"
    return original(host, *args, **kwargs)


socket.getaddrinfo = resolve
runpy.run_path(str(Path(__file__).with_name("opencode_smoke.py")), run_name="__main__")
