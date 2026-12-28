"""Kuasar Sandbox v0.4.0 Stable: local SDK and Deep Agents adapter witness.

Run ONLY inside the isolated official Workbench Demo after snapshot-template build.
It refuses other endpoints (including E2B cloud); accepts no user/model inputs.
The Deep Agents tool call uses a deterministic offline scripted model, not a real LLM.
"""
import os, re, socket, time, sys, shlex, json
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
from importlib.metadata import version

# Scope DNS strictly to the task-owned Workbench bridge. Reuse documented demo's
# loopback fixture; this is not a change to SDK methods or packages.  Real sites use
# their own configured wildcard DNS and certificate.
if os.getenv("E2B_DOMAIN") != "sandboxes.demo.local" or os.getenv("E2B_API_URL") != "https://api.sandboxes.demo.local":
    raise RuntimeError("Refuse any endpoint outside the isolated Workbench fixture.")
if not os.environ.get("E2B_API_KEY") or not os.getenv("SSL_CERT_FILE"):
    raise RuntimeError("Missing Workbench local credentials or trusted certificate.")
if os.getenv("KUASAR_GROUP"):
    raise RuntimeError("Standalone fixture only.")
for key in ("HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","http_proxy","https_proxy","all_proxy",
            "LANGSMITH_API_KEY","LANGCHAIN_API_KEY","ANTHROPIC_API_KEY","OPENAI_API_KEY","GOOGLE_API_KEY"):
    os.environ.pop(key,None)
os.environ["NO_PROXY"]="*"
os.environ["LANGSMITH_TRACING"]="false"
os.environ["LANGCHAIN_TRACING_V2"]="false"
os.environ["DO_NOT_TRACK"]="1"
original=socket.getaddrinfo
allowed=re.compile(r"^(?:49983|49999)-[a-z0-9-]+\.sandboxes\.demo\.local$")
def local_dns(host,*args,**kwargs):
    name=host.decode() if isinstance(host,bytes) else host
    if isinstance(name,str) and allowed.fullmatch(name):
        host="127.0.0.2"
    elif name not in ("api.sandboxes.demo.local","localhost","127.0.0.1","127.0.0.2","::1"):
        raise OSError("Blocked non-fixture DNS")
    actual=original(host,*args,**kwargs)
    import ipaddress
    if any(not ipaddress.ip_address(x[4][0]).is_loopback for x in actual):
        raise OSError("Resolved endpoint is not loopback")
    return actual
socket.getaddrinfo=local_dns

from e2b import Sandbox
from langchain_e2b import E2BSandbox
from framework_check import framework_execute

PIN={"e2b":"2.25.1","langchain-e2b":"0.0.5","deepagents":"0.6.12"}
assert all(version(p)==v for p,v in PIN.items()), "Pinned package mismatch"
print("PACKAGES",json.dumps(PIN,sort_keys=True),flush=True)
opts={"domain":os.environ["E2B_DOMAIN"],"api_url":os.environ["E2B_API_URL"],"api_key":os.environ["E2B_API_KEY"]}
template=os.environ["TEMPLATE_ID"]
assert template and len(template)<256
base="/tmp/kuasar-adapter-proof"
src=base+"/input.txt"
dst=base+"/result.txt"
data=b"alpha\nbeta\ngamma\n"
expected=b"ALPHA\nBETA\nGAMMA\n"
s=None
sid=None
def command(b,c,expect=None):
    res=b.execute(c,timeout=15)
    assert res.exit_code==0, res.output
    if expect is not None:
        assert res.output.strip()==expect, res.output
    return res.output.strip()
def verify_bytes(b,path,expected):
    replies=b.download_files([path])
    assert len(replies)==1 and replies[0].error is None, replies
    assert replies[0].content==expected
try:
    s=Sandbox.create(template,timeout=300,**opts)
    sid=s.sandbox_id
    b=E2BSandbox(sandbox=s,workdir="/tmp",timeout=15)
    assert b.id==sid
    command(b,"mkdir -m 700 "+shlex.quote(base))
    initial_boot=command(b,"cat /proc/sys/kernel/random/boot_id")
    uploaded=b.upload_files([(src,data)])
    assert len(uploaded)==1 and uploaded[0].error is None,uploaded
    verify_bytes(b,src,data)
    code="from pathlib import Path; Path("+repr(dst)+").write_bytes(Path("+repr(src)+").read_bytes().upper())"
    command(b,"python3 -c "+shlex.quote(code))
    verify_bytes(b,dst,expected)
    print("ADAPTER upload, execute transform, native download exact bytes PASS",flush=True)
    s.pause()
    print("PAUSE PASS",flush=True)
    s=Sandbox.connect(sid,**opts)
    b=E2BSandbox(sandbox=s,workdir="/tmp",timeout=15)
    assert b.id==sid
    command(b,"cat /proc/sys/kernel/random/boot_id",initial_boot)
    verify_bytes(b,src,data)
    verify_bytes(b,dst,expected)
    assert command(b,"wc -l < "+shlex.quote(dst))=="3"
    print("RESUME same sandbox ID and Guest boot; input/result intact; second command PASS",flush=True)
    # One actual built-in Deep Agents execute tool routed via wrapped E2B sandbox.
    marker="KUA-FRAMEWORK-3-LINES"
    result=framework_execute(b,"test \"$(wc -l < "+shlex.quote(dst)+")\" = 3 && printf "+shlex.quote(marker),marker)
    print("FRAMEWORK actual Deep Agents graph -> execute tool -> E2B adapter -> same resumed guest, scripted mock model PASS",flush=True)
finally:
    if sid:
        if not Sandbox.kill(sid,**opts):
            raise RuntimeError("Kill did not return true")
        path=opts["api_url"].rstrip("/")+"/sandboxes/"+quote(sid,safe="")
        request=Request(path,headers={"X-API-Key":opts["api_key"]},method="GET")
        for _ in range(20):
            try:
                with urlopen(request,timeout=5) as response:
                    assert response.status==200 and json.load(response)["sandboxID"]==sid
            except HTTPError as error:
                if error.code!=404: raise
                print("DELETE exact sandbox HTTP 404 PASS",flush=True)
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("Exact sandbox still visible after successful deletion")
print("STABLE ADAPTER AND FRAMEWORK WITNESS PASS",flush=True)
