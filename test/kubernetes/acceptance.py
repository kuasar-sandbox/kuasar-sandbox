#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run destructive Pilot acceptance checks in a dedicated two-node Kubernetes lab."""
import argparse
import datetime as dt
import importlib.util
import ipaddress
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
from urllib.parse import urlsplit


def require(value, message):
    if not value:
        raise RuntimeError(message)
    return value


def wait(what, check, seconds=300):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(2)
    raise TimeoutError(what)


def condition(resource, name):
    return next((c for c in resource.get("status", {}).get("conditions", [])
                 if c["type"] == name), {})


def ready(resource, name="Ready"):
    return condition(resource, name).get("status") == "True"


def policy(host, port, allow):
    acl = [{"action": "deny"}]
    if allow:
        acl.insert(0, {"action": "allow", "destination": [host + "/32"],
                       "protocol": ["tcp"], "ports": [str(port)]})
    return {"areas": [{"vni": 7, "pools": [{"name": "public", "maxConnections": 4096}],
                       "acl": acl}]}


LAB = {"app.kubernetes.io/managed-by": "pilot-acceptance"}


def pinned(ref):
    require(re.fullmatch(r"[^@\s]+@sha256:[0-9a-f]{64}", ref), "a digest-pinned image is required")
    return ref.split("@")[1]


def worker_set(name, node, count, storage, egress):
    return {"apiVersion": "pilot.kuasar-sandbox.io/v1alpha1", "kind": "WorkerSet",
            "metadata": {"name": name, "labels": LAB}, "spec": {
                "replicas": count,
                "resources": {"limits": {"cpu": "4", "memory": "9Gi"}},
                "template": {"spec": {"nodeSelector": {"kubernetes.io/hostname": node}}},
                "volumeClaimTemplate": {"spec": {
                    "storageClassName": storage, "accessModes": ["ReadWriteOnce"],
                    "resources": {"requests": {"storage": "32Gi"}}}},
                "egress": egress}}


class Suite:
    def __init__(self, args):
        self.args = args
        self.kube = ["kubectl", "-n", args.namespace]
        self.seed = args.artifacts / "seed"
        spec = importlib.util.spec_from_file_location("quickstart", args.piloter / "hack/quickstart.py")
        self.quick = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.quick)
        self.template, _, _, _, _, self.key = self.quick.read_seed(self.seed)
        self.target = urlsplit(args.probe_url)
        require(self.target.scheme == "http" and not self.target.username and
                not self.target.query and not self.target.fragment and
                re.fullmatch(r"/[a-zA-Z0-9_./-]*", self.target.path), "expected http://IPv4:port/path")
        self.host = str(ipaddress.IPv4Address(self.target.hostname))
        self.port = self.target.port or 80
        self.names = ["pilot-a-0", "pilot-b-0", "pilot-b-1"]
        self.report = args.output / "events.jsonl"
        args.output.mkdir(exist_ok=True, parents=True)
        self.report.touch(exist_ok=False)

    def record(self, event, **facts):
        line = json.dumps({"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                           "event": event, **facts}, sort_keys=True)
        print(line, flush=True)
        with self.report.open("a") as out:
            print(line, file=out)

    def k(self, *args, data=None, ns=None, timeout=60):
        kube = ["kubectl", "-n", ns] if ns else self.kube
        return subprocess.run([*kube, *args], text=True, input=data, stdout=subprocess.PIPE,
                              check=True, timeout=timeout).stdout

    def get(self, obj, ns=None):
        return json.loads(self.k("get", obj, *(["--ignore-not-found"] if "/" in obj else []), "-ojson", ns=ns) or "{}")

    def patch(self, obj, data):
        return self.k("patch", obj, "--type=merge", "-p", json.dumps(data))

    def shell(self, name, cmd, timeout=60):
        return self.k("exec", name, "-c", "worker", "--", "sh", "-ec", cmd, timeout=timeout).strip()

    def workers(self):
        return {w["metadata"]["name"]: w for w in self.get("workers")["items"]}

    def settled(self, group):
        obj = self.get("workerset/" + group)
        status = obj.get("status", {})
        return ready(obj) and status.get("observedGeneration") == obj["metadata"]["generation"] and (
            status.get("currentRevision") == status.get("updateRevision"))

    def check_candidate(self):
        args = self.args
        actual = subprocess.check_output(["kubectl", "config", "current-context"], text=True).strip()
        require(args.context and actual == args.context, "--context must match the dedicated lab context")
        require(args.node_hook.is_file(), "a lab-specific node power hook is required")
        pair = json.loads((args.piloter / "config/compatibility.json").read_bytes())
        require(pair["schema"] == 1 and pair["platform"] == "linux/amd64", "unexpected candidate format")
        pilot, worker = pinned(pair["pilotImage"]), pinned(pair["workerImage"])
        require(worker == pair["nodeInfra"]["manifest_digest"], "Worker differs from build record")
        if args.previous_image:
            require(pinned(args.previous_image) != worker, "select a distinct previous Worker image")
        pods = self.get("pods", ns="pilot-system")["items"]
        operators = [p for p in pods if p["metadata"].get("labels", {}).get(
            "app.kubernetes.io/name") == "pilot-operator" and not p["metadata"].get("deletionTimestamp")]
        require(len(operators) >= 2 and all(ready(p) for p in operators), "wait for both operator replicas")
        worker_images = set()
        for pod in operators:
            op = next(c for c in pod["spec"]["containers"] if c["name"] == "operator")
            require(pinned(op["image"]) == pilot, "unexpected operator image")
            for flag, digest in (("--worker-image=", worker), ("--helper-image=", pilot)):
                require([pinned(v[len(flag):]) for v in op["args"] if v.startswith(flag)] == [digest],
                        "unexpected operator argument " + flag)
            worker_images.update(v.split("=", 1)[1] for v in op["args"] if v.startswith("--worker-image="))
        require(len(worker_images) == 1, "inconsistent Worker image across operator replicas")
        self.worker_image = worker_images.pop()
        self.record("candidate", pilot=pilot, worker=worker, revision=pair["piloter"]["revision"],
                    native=pair["nodeInfra"]["source_revision"], context=actual)
        return pilot, worker

    def provision(self):
        args = self.args
        pilot, worker = self.check_candidate()
        require(not self.workers() and not self.get("pods")["items"], "use an empty Pilot namespace")
        existing = {s["metadata"]["name"]: s for s in self.get("workersets")["items"]}
        # Reuse only stopped groups created by a previous invocation. Never delete
        # storage, adopt a live group or force removal of a lifecycle guard.
        for group, obj in existing.items():
            require(group in ("pilot-a", "pilot-b") and obj["spec"].get("replicas") == 0 and
                    LAB.items() <= obj["metadata"].get("labels", {}).items() and
                    not obj["metadata"].get("deletionTimestamp"), "unexpected WorkerSet in lab namespace")
        require(args.primary != args.secondary, "two distinct Nodes are required")
        require(self.get("configmap/pilot-site"), "install the local Bundle site first")
        require(self.get("storageclass/" + args.storage_class).get("volumeBindingMode") ==
                "WaitForFirstConsumer", "wait for scheduling before provisioning storage")
        plans = []
        for group, node, count in (("pilot-a", args.primary, 1), ("pilot-b", args.secondary, 2)):
            host = self.get("node/" + node)
            require(ready(host), "Node unavailable: " + node)
            label = host["metadata"]["labels"]["kubernetes.io/hostname"]
            manifest = worker_set(group, label, count, args.storage_class, policy(self.host, self.port, False))
            manifest["spec"]["image"] = self.worker_image
            plans.append(manifest)
        for manifest in plans:
            group = manifest["metadata"]["name"]
            if group in existing:
                self.patch("workerset/" + group, {"spec": manifest["spec"]})
            else:
                self.k("create", "-f", "-", data=json.dumps(manifest))
        self.record("created", primary=args.primary, secondary=args.secondary)
        wait("three available Workers", lambda: all(self.settled(g) for g in ("pilot-a", "pilot-b")))
        workers = self.workers()
        volumes = set()
        for name, node in zip(self.names, [args.primary, args.secondary, args.secondary]):
            status = workers[name]["status"]
            require(status["nodeName"] == node and ready(workers[name], "EgressReady"), name + " placement")
            init = self.get("pod/" + name)["spec"]["initContainers"]
            helper = next(c["image"] for c in init if c["name"] == "pilot-install")
            require(pinned(helper) == pilot and pinned(self.image(name)) == worker, "unexpected Pod images")
            volumes.add(status["dataVolumeUID"])
            self.record("worker", name=name, node=node, pod=status["podRef"]["uid"],
                        volume=status["dataVolumeUID"], image=self.image(name))
        require(len(volumes) == 3, "Workers must use separate volumes")

    def image(self, name):
        return next(c["image"] for c in self.get("pod/" + name)["spec"]["containers"] if c["name"] == "worker")

    def sdk(self):
        subprocess.run([sys.executable, self.args.piloter / "hack/quickstart.py",
                        "--seed-dir", self.seed, "--existing", *self.names,
                        "--namespace", self.args.namespace, "--user", "root"], check=True, timeout=600)
        self.record("sdk", workers=self.names)

    def traffic(self, name, expected):
        from e2b import Sandbox
        from e2b.exceptions import SandboxException
        state = self.get("worker/" + name)["status"]["egress"]
        network = {"transit_gateway_ip": state["transitGatewayIP"], "transit_geneve_vni": 7}
        request = (f"exec 3<>/dev/tcp/{self.host}/{self.port}; "
                   f"printf 'GET {self.target.path} HTTP/1.0\\r\\nHost: {self.host}\\r\\n\\r\\n' >&3; "
                   "head -1 <&3")
        cmd = "timeout 4 bash -ec " + shlex.quote(request) + " || echo blocked"
        with self.quick.forward(self.kube, name) as ports:
            deadline = time.monotonic() + 90
            while True:
                try:
                    sandbox = Sandbox.create(
                        self.template, timeout=90, api_key=self.key,
                        api_url=f"http://127.0.0.1:{ports['3000']}",
                        sandbox_url=f"http://127.0.0.1:{ports['3001']}",
                        headers={"X-Kuasar-Sandbox-Network": json.dumps(network)})
                    break
                except SandboxException as exc:
                    if "node resources temporarily unavailable" not in str(exc) or time.monotonic() >= deadline:
                        raise
                    time.sleep(2)
            try:
                result = sandbox.commands.run(cmd, user="root", cwd="/tmp")
                status = result.stdout.strip()
                require(status.startswith(("HTTP/1.0 200 ", "HTTP/1.1 200 ")) if expected else status == "blocked",
                        f"{name}: unexpected HTTP probe result, expected allow={expected}")
            finally:
                sandbox.kill()
        self.record("traffic", name=name, allowed=expected)

    def apply_policy(self, allow):
        before = self.workers()
        for group in ("pilot-a", "pilot-b"):
            self.patch("workerset/" + group, {"spec": {"egress": policy(self.host, self.port, allow)}})

        def observed():
            workers = self.workers()
            for group in ("pilot-a", "pilot-b"):
                obj = self.get("workerset/" + group)
                if obj["status"]["observedGeneration"] != obj["metadata"]["generation"]:
                    return False
                for name in self.names:
                    if not name.startswith(group):
                        continue
                    worker = workers[name]
                    require(worker["status"]["podRef"] == before[name]["status"]["podRef"], "Area changed Pod")
                    if not (ready(worker, "EgressReady") and worker["status"].get("egress", {}).get(
                            "appliedAreasRevision") == obj["status"]["areasRevision"]):
                        return False
            return True

        wait("Area confirmation", observed, 180)
        self.record("policy", allowed=allow)

    def interrupt(self):
        # Inject a failure between policy publication and acknowledgment.
        # The controller issues a real tighten request, PID 1 closes the old
        # gateway and the next reconcile must apply the new policy unaided.
        name = "pilot-a-0"
        obj = self.get("worker/" + name)
        before = obj["status"]["podRef"]
        previous = require(obj["status"].get("egress", {}).get("appliedAreasRevision"),
                           "expected an acknowledged policy before fault injection")
        dropin = "/run/systemd/system/connector-egress.service.d/99-acceptance.conf"
        self.shell(name, "path=" + dropin + r"""
test ! -e "$path"
mkdir -p "$(dirname "$path")"
printf '%s\n' '[Service]' 'ExecReload=' \
  'ExecReload=/usr/bin/touch /run/acceptance-handoff' 'ExecReload=/bin/sleep 15' >"$path"
systemctl daemon-reload
""")
        try:
            self.patch("workerset/pilot-a", {"spec": {"egress": policy(self.host, self.port, False)}})
            self.shell(name, r"""
# ConfigMap projection may take a full kubelet sync before reload begins.
for i in $(seq 1 1800); do test ! -e /run/acceptance-handoff || break; sleep .1; done
test -e /run/acceptance-handoff
test -e /run/node-infra/cri-egress.pending
systemctl kill --kill-whom=main --signal=KILL node-infra-cri-reload
for i in $(seq 1 100); do
  if test -e /run/node-infra/cri-egress.closed && systemctl is-failed --quiet node-infra-cri-reload; then
    ! systemctl is-active --quiet connector-egress || exit 1
    test ! -e /run/node-infra/cri-areas.applied && exit 0
  fi
  sleep .1
done
exit 1
""", timeout=220)
            self.record("reload_interrupted", name=name, gateway="closed")
        finally:
            self.shell(name, f"rm -f {dropin} /run/acceptance-handoff; systemctl daemon-reload")

        def recovered():
            worker = self.get("worker/" + name)
            require(worker["status"]["podRef"] == before, "interrupted reload replaced Pod")
            applied = worker["status"].get("egress", {}).get("appliedAreasRevision")
            return ready(worker, "EgressReady") and ready(worker) and applied and applied != previous and (
                applied == self.get("workerset/pilot-a")["status"].get("areasRevision"))

        wait("automatic Egress recovery", recovered, 120)
        self.shell(name, "systemctl is-active --quiet connector-egress; "
                         "test ! -e /run/node-infra/cri-egress.closed; "
                         "test ! -e /run/node-infra/cri-egress.pending")
        self.record("reload_recovered", name=name, pod=before["uid"])

    def egress(self):
        for name in self.names:
            self.traffic(name, False)
        self.apply_policy(True)
        for name in self.names:
            self.traffic(name, True)
        self.interrupt()
        self.apply_policy(False)
        for name in self.names:
            self.traffic(name, False)

    def failover(self):
        def leader():
            return self.get("lease/pilot-operator", ns="pilot-system")["spec"]["holderIdentity"]
        previous = leader()
        pods = self.get("pods", ns="pilot-system")["items"]
        names = [p["metadata"]["name"] for p in pods if ready(p) and
                 p["metadata"]["labels"].get("app.kubernetes.io/name") == "pilot-operator"]
        require(len(names) >= 2, "at least two available operator replicas required")
        name = next(p for p in names if previous.startswith(p + "-"))
        self.k("delete", "pod/" + name, "--wait=false", ns="pilot-system")
        # A valid, disposable API request still has to pass admission.
        def elected():
            self.k("annotate", "worker/pilot-a-0", "acceptance=true", "--dry-run=server")
            return leader() != previous
        wait("operator election", elected, 90)
        self.k("rollout", "status", "deployment/pilot-operator", "--timeout=90s",
               ns="pilot-system", timeout=100)
        self.record("leader_transfer", old=previous, new=leader())

    @staticmethod
    def identity(worker):
        return {key: worker["status"][key] for key in
                ("dataClaimUID", "dataVolumeUID", "dataBindingUID", "dataKeyUID", "nodeUID")}

    def rollout(self):
        group = "workerset/pilot-b"
        original = self.image("pilot-b-0")
        previous = self.args.previous_image
        require(previous != original, "--previous-image must differ from the candidate")
        updates = ({"image": previous}, {"image": original}) if previous else tuple(
            {"template": {"metadata": {"annotations": {"acceptance-revision": revision}}}}
            for revision in ("second", None))
        for update in updates:
            before = self.workers()
            order = []
            self.patch(group, {"spec": update})

            def ordered():
                workers = self.workers()
                pair = self.names[1:]
                require(any(ready(workers[n], "Available") for n in pair), "both Workers unavailable")
                for n in pair:
                    status = workers[n]["status"]
                    if n not in order and status.get("podRef") and status["podRef"] != before[n]["status"]["podRef"]:
                        require(n == pair[1 - len(order)], "ordinal replacement out of order")
                        if order:
                            require(ready(workers[order[0]], "Available"), "second replacement before readiness")
                        order.append(n)
                return len(order) == 2 and self.settled("pilot-b")

            wait("ordered rollout", ordered, 450)
            current = self.workers()
            for name in self.names:
                require(self.identity(current[name]) == self.identity(before[name]), name + " lost its binding")
            for name in self.names[1:]:
                require(self.image(name) == update.get("image", original), name + " image differs")
            self.record("rollout", order=order, revision=self.get(group)["status"]["currentRevision"],
                        image=self.image("pilot-b-0"))
            self.traffic("pilot-b-0", False)

    def outage(self):
        args = self.args
        name = "pilot-b-0"
        before = self.workers()
        pod = before[name]["status"]["podRef"]["uid"]
        require(self.args.node_hook.is_file(), "a lab-specific node power hook is required")

        def power(action):
            subprocess.run([args.node_hook.resolve(), action, args.secondary], timeout=90, check=True)

        def maintenance(value):
            self.patch("worker/" + name, {"metadata": {"annotations": {
                "pilot.kuasar-sandbox.io/maintenance": value}}})

        def fenced():
            workers = self.workers()
            for n in self.names[1:]:
                require(workers[n]["status"]["podRef"] == before[n]["status"]["podRef"],
                        "replacement while Node unreachable")
                if condition(workers[n], "Ready").get("reason") != "RecoveryBlocked":
                    return False
                require(not ready(workers[n], "Available") and not ready(workers[n], "EgressReady"),
                        "unavailable Node still reported as serving")
            return True

        try:
            power("stop")
            wait("Node unavailable", lambda: not ready(self.get("node/" + args.secondary)), 120)
            maintenance("true")
            wait("unavailable Workers fenced", fenced, 75)
            self.traffic("pilot-a-0", False)
            require(fenced(), "unavailable Node lost protection")
            self.record("node_unavailable", node=args.secondary, pod=pod, state="RecoveryBlocked")
        finally:
            power("start")
        wait("Node Ready", lambda: ready(self.get("node/" + args.secondary)), 180)
        wait("verified Worker stop", lambda: condition(self.get("worker/" + name), "Ready").get("reason")
             == "Maintenance" and not self.get("pod/" + name), 240)
        maintenance(None)
        wait("Worker recovered", lambda: self.settled("pilot-b"))
        current = self.workers()
        for n in self.names[1:]:
            require(self.identity(before[n]) == self.identity(current[n]), n + " lost data identity")
        new = current[name]["status"]["podRef"]["uid"]
        require(new != pod, "maintenance did not replace the Pod")
        # Reuse the original API key and Bundle. Do not reinstall either after recovery.
        self.traffic(name, False)
        self.record("node_recovered", node=args.secondary, old=pod, new=new, **self.identity(current[name]))

    def retire(self):
        claims = [worker["status"]["dataClaimName"] for worker in self.workers().values()]
        for group in ("pilot-a", "pilot-b"):
            self.patch("workerset/" + group, {"spec": {"replicas": 0}})
        wait("retirement", lambda: not self.workers() and not self.get("pods")["items"], 300)
        for claim in claims:
            require(self.get("pvc/" + claim)["status"]["phase"] == "Bound", "retained claim missing")
        self.record("retired", retained_claims=len(claims))

    def run(self):
        self.provision()
        self.sdk()
        self.egress()
        self.failover()
        self.rollout()
        self.outage()
        self.retire()


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--context", help="expected current context of the disposable cluster")
    p.add_argument("--artifacts", type=Path, required=True)
    p.add_argument("--piloter", type=Path, required=True)
    p.add_argument("--namespace", required=True)
    p.add_argument("--primary", required=True)
    p.add_argument("--secondary", required=True)
    p.add_argument("--storage-class", required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--probe-url", required=True)
    p.add_argument("--node-hook", type=Path, required=True)
    p.add_argument("--previous-image")
    return p.parse_args()


if __name__ == "__main__":
    Suite(cli()).run()
