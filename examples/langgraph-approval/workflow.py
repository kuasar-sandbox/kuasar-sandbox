"""Stateful LangGraph approval example for Kuasar Sandbox v0.4.0.
No model, no external action beyond an isolated test sandbox and its deletion.
"""
from __future__ import annotations
import argparse, json, os, shlex, socket, subprocess, sys, time, uuid, ipaddress, re
from pathlib import Path
from typing import TypedDict
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from urllib.parse import quote

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGGRAPH_STRICT_MSGPACK"] = "true"
os.environ["DO_NOT_TRACK"] = "1"
from langgraph.graph import StateGraph, START, END
from langgraph.types import Command, interrupt
from langgraph.checkpoint.sqlite import SqliteSaver

SOURCE = Path(__file__).with_name("guest_job.py")
MARKER = "approval-wait-fixture-v1"

class State(TypedDict, total=False):
    sandbox_id: str
    initial: dict
    paused: bool
    approved: bool
    final: dict
    deleted: bool

def check_initial(data):
    assert data["count"] == 4 and data["totals"] == {"East":270,"West":130}
    assert data["marker"] == MARKER and re.fullmatch("[0-9a-f]{32}",data["nonce"])

def check_identity(data, initial):
    assert data["pid"] == initial["pid"]
    assert data["nonce"] == initial["nonce"]
    assert data["marker"] == MARKER

class LocalFixture:
    """Local control only. A local child persists; pause is simulated, no MicroVM."""
    def __init__(self, directory):
        self.root = directory / "fixture"
        self.meta = self.root / "local.json"
    def create(self):
        self.root.mkdir(mode=0o700)
        sid = str(uuid.uuid4())
        self.meta.write_text(json.dumps({"id":sid,"paused":False}), encoding="utf-8")
        subprocess.Popen([sys.executable, str(SOURCE), str(self.root), "serve", "--local-files"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(50):
            if (self.root / "mailbox").exists(): break
            time.sleep(.1)
        else: raise RuntimeError("Local fixture startup failed")
        return sid
    def _meta(self,sid):
        d=json.loads(self.meta.read_text())
        assert d["id"] == sid
        return d
    def call(self,sid,cmd):
        assert not self._meta(sid)["paused"]
        return json.loads(subprocess.check_output([sys.executable,str(SOURCE),str(self.root),cmd,"--local-files"],timeout=10))
    def pause(self,sid):
        d=self._meta(sid); d["paused"]=True; self.meta.write_text(json.dumps(d))
    def resume(self,sid):
        d=self._meta(sid); assert d["paused"]; d["paused"]=False; self.meta.write_text(json.dumps(d))
    def delete(self,sid):
        d=self._meta(sid); d["paused"]=False; self.meta.write_text(json.dumps(d))
        self.call(sid,"exit")
        self.meta.unlink()
        assert not self.meta.exists()

class WorkbenchFixture:
    """Use only the isolated standalone Workbench Demo fixture."""
    def __init__(self,directory):
        if os.getenv("E2B_DOMAIN") != "sandboxes.demo.local" or os.getenv("E2B_API_URL") != "https://api.sandboxes.demo.local" or not os.getenv("SSL_CERT_FILE") or not os.getenv("E2B_API_KEY") or os.getenv("KUASAR_GROUP"):
            raise RuntimeError("Only a new isolated standalone Workbench Demo is accepted")
        for k in ("HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","http_proxy","https_proxy","all_proxy","LANGSMITH_API_KEY","LANGCHAIN_API_KEY","OPENAI_API_KEY","ANTHROPIC_API_KEY","GOOGLE_API_KEY"):
            os.environ.pop(k,None)
        os.environ["NO_PROXY"]="*"
        original=socket.getaddrinfo
        def dns(host,*args,**kwargs):
            name=host.decode() if isinstance(host,bytes) else host
            if isinstance(name,str) and re.fullmatch(r"49983-[a-z0-9-]+\.sandboxes\.demo\.local",name):
                host="127.0.0.2"
            elif name not in ("api.sandboxes.demo.local","localhost","127.0.0.1","127.0.0.2","::1"):
                raise OSError("Blocked nonfixture DNS")
            result=original(host,*args,**kwargs)
            if any(not ipaddress.ip_address(x[4][0]).is_loopback for x in result):
                raise OSError("Nonloopback result")
            return result
        socket.getaddrinfo=dns
        from e2b import Sandbox
        from importlib.metadata import version
        assert version("e2b")=="2.25.1"
        self.Sandbox=Sandbox
        self.opts={k:os.environ[v] for k,v in {"api_url":"E2B_API_URL","api_key":"E2B_API_KEY","domain":"E2B_DOMAIN"}.items()}
        self.template=os.environ["TEMPLATE_ID"]
        self.root="/tmp/kuasar-approval-fixture"
        self.current=None
        self.directory=directory
    def create(self):
        s=self.Sandbox.create(self.template,timeout=300,**self.opts)
        self.current=s
        # Journal immediately, then prepare. Never replay an uncertain create.
        (self.directory/"created-id").write_text(s.sandbox_id,encoding="utf-8")
        self._run("mkdir -m 700 "+self.root)
        s.files.write(self.root+"/guest_job.py",SOURCE.read_text(encoding="utf-8"))
        cmd="nohup python3 "+self.root+"/guest_job.py "+self.root+" serve </dev/null >/dev/null 2>&1 &"
        self._run(cmd)
        for _ in range(50):
            try:
                self.call(s.sandbox_id,"inspect"); break
            except Exception: time.sleep(.1)
        else: raise RuntimeError("Guest job unavailable")
        return s.sandbox_id
    def _run(self,cmd):
        r=self.current.commands.run(cmd,timeout=10)
        assert r.exit_code==0
        return r.stdout.strip()
    def _same(self,sid):
        assert self.current is not None and self.current.sandbox_id == sid
    def call(self,sid,cmd):
        self._same(sid)
        return json.loads(self._run("python3 "+self.root+"/guest_job.py "+self.root+" "+shlex.quote(cmd)))
    def pause(self,sid):
        self._same(sid)
        self.current.pause()
        path=self.opts["api_url"]+"/sandboxes/"+quote(sid,safe="")
        q=Request(path,headers={"X-API-Key":self.opts["api_key"]},method="GET")
        for _ in range(30):
            with urlopen(q,timeout=5) as response:
                body=json.load(response)
                assert body["sandboxID"]==sid
                if body["state"]=="paused": return
            time.sleep(.5)
        raise RuntimeError("Exact sandbox did not reach paused state")
    def resume(self,sid):
        self.current=self.Sandbox.connect(sid,**self.opts); self._same(sid)
    def delete(self,sid):
        self.Sandbox.kill(sid,**self.opts)
        path=self.opts["api_url"]+"/sandboxes/"+quote(sid,safe="")
        q=Request(path,headers={"X-API-Key":self.opts["api_key"]},method="GET")
        for _ in range(20):
            try:
                with urlopen(q,timeout=5) as r:
                    assert json.load(r)["sandboxID"]==sid
            except HTTPError as err:
                if err.code==404: return
                raise
            time.sleep(.5)
        raise RuntimeError("Exact sandbox still visible")

def graph_for(backend, directory, checkpointer):
    def prepare(s):
        # Explicit guard against duplicate provisioning. Failure requires operator cleanup.
        with (directory/"create-intent").open("x",encoding="utf-8") as f: f.write("started\n")
        sid=backend.create()
        p=directory/"created-id"
        if not p.exists(): p.write_text(sid,encoding="utf-8")
        initial=backend.call(sid,"inspect")
        check_initial(initial)
        return {"sandbox_id":sid,"initial":initial}
    def pause(s):
        backend.pause(s["sandbox_id"])
        return {"paused":True}
    def approval(s):
        # No external side effects here: LangGraph restarts this node on resume.
        result=interrupt({"question":"Finish the sales report?","count":4,"total":400})
        if not isinstance(result,bool): raise ValueError("Boolean approval required")
        return {"approved":result}
    def finish(s):
        backend.resume(s["sandbox_id"])
        first=backend.call(s["sandbox_id"],"inspect")
        check_initial(first); check_identity(first,s["initial"])
        final=backend.call(s["sandbox_id"],"finish")
        check_identity(final,s["initial"])
        assert final["count"]==8 and final["totals"]=={"East":400,"West":340}
        return {"final":final}
    def cleanup(s):
        backend.delete(s["sandbox_id"])
        return {"deleted":True}
    b=StateGraph(State)
    for n,fn in (("prepare",prepare),("pause",pause),("approval",approval),("finish",finish),("cleanup",cleanup)):
        b.add_node(n,fn)
    b.add_edge(START,"prepare"); b.add_edge("prepare","pause"); b.add_edge("pause","approval")
    b.add_conditional_edges("approval",lambda s:"finish" if s["approved"] else "cleanup",{"finish":"finish","cleanup":"cleanup"})
    b.add_edge("finish","cleanup"); b.add_edge("cleanup",END)
    return b.compile(checkpointer=checkpointer)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["start","approve","reject","cleanup"])
    p.add_argument("directory",type=Path)
    p.add_argument("--backend",choices=["local-control","workbench"],default="local-control")
    a=p.parse_args()
    d=a.directory.resolve()
    if a.mode=="start":
        d.mkdir(mode=0o700)
        (d/"backend").write_text(a.backend)
        (d/"thread-id").write_text(str(uuid.uuid4()))
    else:
        assert (d/"backend").read_text()==a.backend
    backend=LocalFixture(d) if a.backend=="local-control" else WorkbenchFixture(d)
    if a.mode=="cleanup":
        backend.delete((d/"created-id").read_text())
        print("CLEANUP COMPLETE")
        return
    config={"configurable":{"thread_id":(d/"thread-id").read_text()}}
    with SqliteSaver.from_conn_string(str(d/"graph.sqlite")) as saver:
        g=graph_for(backend,d,saver)
        if a.mode=="start":
            result=g.invoke({},config)
            assert result.get("__interrupt__") and result.get("paused") and not result.get("deleted")
            print("PAUSED AT APPROVAL; persisted graph state; coordinator exits")
        else:
            snapshot=g.get_state(config)
            assert snapshot.next == ("approval",) and snapshot.values.get("paused")
            assert snapshot.values["sandbox_id"]==(d/"created-id").read_text()
            result=g.invoke(Command(resume=a.mode=="approve"),config)
            assert result["deleted"] and not g.get_state(config).next
            assert bool(result.get("final"))==(a.mode=="approve")
            print("APPROVAL FINISHED; retained guest PID/nonce/file verified; total $740; deleted" if a.mode=="approve" else "REJECTION FINISHED; job not resumed; deleted")
        print("MODE:",a.backend)

if __name__=="__main__":
    main()
