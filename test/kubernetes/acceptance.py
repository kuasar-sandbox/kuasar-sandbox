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
import uuid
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
        prefix = "lab-" + uuid.uuid4().hex[:8]
        self.groups = [prefix + "-a", prefix + "-b"]
        self.names = [self.groups[0] + "-0", self.groups[1] + "-0", self.groups[1] + "-1"]
        self.owners = {}
        self.history = []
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
        result = {}
        for worker in self.get("workers")["items"]:
            name = worker["metadata"]["name"]
            require(name in self.names, "unexpected Worker in lab namespace")
            group = name.rsplit("-", 1)[0]
            require(any(r.get("controller") and r["uid"] == self.owners.get(group)
                        for r in worker["metadata"]["ownerReferences"]), name + " changed ownership")
            result[name] = worker
        return result

    def settled(self, group):
        obj = self.get("workerset/" + group)
        status = obj.get("status", {})
        return (ready(obj) and status.get("observedGeneration") == obj["metadata"]["generation"]
                and status.get("currentRevision") and status["currentRevision"] == status.get("updateRevision")
                and not status.get("activeWorker"))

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
        # Never adopt an existing group, even if it belongs to an older run.
        for group, obj in existing.items():
            require(group not in self.groups and obj["spec"].get("replicas") == 0 and
                    LAB.items() <= obj["metadata"].get("labels", {}).items() and
                    not obj["metadata"].get("deletionTimestamp"), "unexpected WorkerSet in lab namespace")
        require(args.primary != args.secondary, "two distinct Nodes are required")
        require(self.get("configmap/pilot-site"), "install the local Bundle site first")
        require(self.get("storageclass/" + args.storage_class).get("volumeBindingMode") ==
                "WaitForFirstConsumer", "wait for scheduling before provisioning storage")
        plans = []
        for group, node, count in ((self.groups[0], args.primary, 1), (self.groups[1], args.secondary, 2)):
            host = self.get("node/" + node)
            require(ready(host), "Node unavailable: " + node)
            label = host["metadata"]["labels"]["kubernetes.io/hostname"]
            manifest = worker_set(group, label, count, args.storage_class, policy(self.host, self.port, False))
            manifest["spec"]["image"] = self.worker_image
            plans.append(manifest)
        for manifest in plans:
            group = manifest["metadata"]["name"]
            created = json.loads(self.k("create", "-f", "-", "-ojson", data=json.dumps(manifest)))
            self.owners[group] = created["metadata"]["uid"]
            self.record("created", group=group, uid=self.owners[group])
        wait("three available Workers", lambda: all(self.settled(g) for g in self.groups))
        workers = self.workers()
        volumes = set()
        for name, node in zip(self.names, [args.primary, args.secondary, args.secondary]):
            status = workers[name]["status"]
            require(status["nodeName"] == node and ready(workers[name], "EgressReady"), name + " placement")
            init = self.get("pod/" + name)["spec"]["initContainers"]
            helper = next(c["image"] for c in init if c["name"] == "pilot-install")
            require(pinned(helper) == pilot and pinned(self.image(name)) == worker, "unexpected Pod images")
            self.remember(workers[name])
            volumes.add(status["dataVolumeUID"])
            self.record("worker", name=name, node=node, pod=status["podRef"]["uid"],
                        volume=status["dataVolumeUID"], image=self.image(name))
        require(len(volumes) == 3, "Workers must use separate volumes")

    def image(self, name):
        return next(c["image"] for c in self.get("pod/" + name)["spec"]["containers"] if c["name"] == "worker")

    def sdk(self, name=None, operation=None):
        names = [name] if name else self.names
        options = ["--bootstrap-operation", operation] if operation else []
        subprocess.run([sys.executable, self.args.piloter / "hack/quickstart.py",
                        "--seed-dir", self.seed, "--existing", *names, *options,
                        "--namespace", self.args.namespace, "--user", "root"], check=True, timeout=600)
        self.record("sdk", workers=names)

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
        target = policy(self.host, self.port, allow)
        changed = {}
        for group in self.groups:
            obj = self.get("workerset/" + group)
            changed[group] = obj["spec"]["egress"] != target
            self.patch("workerset/" + group, {"spec": {"egress": target}})

        def observed():
            for group in self.groups:
                if not self.settled(group):
                    return False
                obj = self.get("workerset/" + group)
                workers = self.workers()
                for name in self.names:
                    if not name.startswith(group):
                        continue
                    worker = workers[name]
                    require(worker["status"]["podRef"] == before[name]["status"]["podRef"], "Area changed Pod")
                    revision = worker["status"]["currentRevision"]
                    require((revision != before[name]["status"]["currentRevision"]) == changed[group],
                            name + " Area revision mismatch")
                    require(revision == obj["status"]["currentRevision"] and not worker["status"].get("update")
                            and self.identity(worker) == self.identity(before[name]), name + " incomplete reload")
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
        name = self.names[0]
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
            self.patch("workerset/" + self.groups[0], {"spec": {"egress": policy(self.host, self.port, False)}})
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
            return (self.settled(self.groups[0]) and ready(worker, "EgressReady") and ready(worker)
                    and applied and applied != previous
                    and worker["status"]["currentRevision"] != obj["status"]["currentRevision"]
                    and applied == self.get("workerset/" + self.groups[0])["status"].get("areasRevision"))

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
            self.k("annotate", "worker/" + self.names[0], "acceptance=true", "--dry-run=server")
            return leader() != previous
        wait("operator election", elected, 90)
        self.k("rollout", "status", "deployment/pilot-operator", "--timeout=90s",
               ns="pilot-system", timeout=100)
        self.record("leader_transfer", old=previous, new=leader())

    @staticmethod
    def identity(worker):
        return {key: worker["status"][key] for key in
                ("dataClaimUID", "dataVolumeUID", "dataBindingUID", "dataKeyUID", "nodeUID")}

    def remember(self, worker):
        status = worker["status"]
        identity = self.identity(worker)
        for key in ("dataClaimUID", "dataVolumeUID", "dataBindingUID", "dataKeyUID"):
            require(identity[key] and all(i[key] != identity[key] for i in self.history),
                    "reused data identity: " + key)
        name = worker["metadata"]["name"]
        self.history.append(dict(identity, claim=status["dataClaimName"]))
        self.record("generation", name=name, worker=worker["metadata"]["uid"],
                    generation=status["activeDataGeneration"], **identity)

    def denied(self, reason, *args):
        result = subprocess.run([*self.kube, *args, "--dry-run=server"],
                                capture_output=True, text=True, timeout=30)
        require(result.returncode and "denied the request" in result.stderr
                and re.search(reason, result.stderr, re.I), "expected admission refusal for " + args[0])

    def action(self, original, phase, operation, action):
        # Automate the operator's approval only for disposable data from this run.
        name = original["metadata"]["name"]
        group = name.rsplit("-", 1)[0]
        obj = self.get("workerset/" + group)
        parent = obj["metadata"]
        require(self.args.retire_test_data and self.owners[group] == parent["uid"]
                and LAB.items() <= parent["labels"].items(), "untrusted test group")
        require(obj["status"].get("activeWorker") == name
                and obj["status"].get("activeOperationID") == operation, "operation slot changed")
        worker = self.workers()[name]
        meta = worker["metadata"]
        update = worker["status"]["update"]
        require(meta["uid"] == original["metadata"]["uid"] and operation
                and update["operationID"] == operation and update["phase"] == phase
                and worker["status"].get("podRef") == original["status"].get("podRef"),
                "operation changed before confirmation")
        self.k("annotate", "worker/" + name, "pilot.kuasar-sandbox.io/action=" + action + ":" + operation,
               "--resource-version=" + meta["resourceVersion"], "--overwrite")
        self.record("action", name=name, action=action, operation=operation, phase=phase)

    def transition(self, original, *, shrink=False, image=None):
        name = original["metadata"]["name"]
        group = name.rsplit("-", 1)[0]
        steps = [("WaitingForDrain", "drain")]
        if image or shrink:
            steps = [("WaitingForRetirement", "drain"), ("Drained", "seal"), ("Sealed", "retire")]
        if image:
            steps.append(("WaitingForBootstrap", "bootstrap"))
        operation = None

        def observed():
            workers = self.workers()
            for peer, obj in workers.items():
                if peer != name and peer.rsplit("-", 1)[0] == group:
                    require(ready(obj, "Available") and not obj["status"].get("update"),
                            peer + " unavailable or updating before confirmation")
            worker = workers[name]
            status = worker["status"]
            update = status.get("update")
            require(worker["metadata"]["uid"] == original["metadata"]["uid"], name + " replaced mid-operation")
            if not update:
                return False
            require(not operation or update["operationID"] == operation, "operation changed")
            if update["phase"] != phase:
                return False
            require(bool(update.get("shrink")) == shrink, "unexpected scale operation")
            if action == "drain":
                require(ready(worker, "Available") and status["podRef"] == original["status"]["podRef"]
                        and status["currentRevision"] == original["status"]["currentRevision"],
                        name + " disrupted before manual drain")
            return worker

        for phase, action in steps:
            worker = wait(name + " " + phase, observed, 300)
            status = worker["status"]
            operation = status["update"]["operationID"]
            if action == "drain":
                self.denied("operation ID", "annotate", "worker/" + name, "--overwrite",
                            "pilot.kuasar-sandbox.io/action=drain:stale-" + operation)
            if action == "bootstrap":
                uid = status["podRef"]["uid"]
                require(not ready(worker, "Available") and status["authorizedPodUID"] == uid
                        and uid != original["status"]["podRef"]["uid"] and self.image(name) == image
                        and status["dataImageDigest"] == pinned(image)
                        and status["activeDataGeneration"] != original["status"]["activeDataGeneration"],
                        name + " unsafe bootstrap")
                for role in ("api", "proxy"):
                    selector = self.get("service/" + name + "-" + role)["spec"]["selector"]
                    require(selector.get("pilot.kuasar-sandbox.io/pod-uid") == "pending",
                            name + " published before bootstrap")
                self.remember(worker)
                self.sdk(name, operation)
                self.traffic(name, False)
            self.action(worker, phase, operation, action)

    def rollout(self):
        group = self.groups[1]
        resource = "workerset/" + group
        pair = self.names[1:]
        original = self.image(pair[0])
        # Same-image replacement must keep the binding with either drain policy.
        updates = [({"template": {"metadata": {"annotations": {"acceptance-revision": value}}}}, manual)
                   for value, manual in (("second", False), (None, True))]
        if self.args.previous_image:
            updates.extend([({"image": self.args.previous_image}, False), ({"image": original}, False)])

        for update, manual in updates:
            policy = "Manual" if manual else "Automatic"
            if self.get(resource)["spec"].get("updateStrategy", {}).get("drainPolicy", "Automatic") != policy:
                self.patch(resource, {"spec": {"updateStrategy": {"drainPolicy": policy}}})
                wait("drain policy", lambda: self.settled(group))
            image = update.get("image")
            before = self.workers()
            order = []
            self.patch(resource, {"spec": update})

            def changed():
                workers = self.workers()
                worker = workers[name]
                status = worker["status"]
                require(any(ready(workers[n], "Available") for n in pair), "both Workers unavailable")
                if (ready(worker, "Available") and not status.get("update")
                        and status.get("podRef") and status["podRef"] != before[name]["status"]["podRef"]
                        and status["currentRevision"] != before[name]["status"]["currentRevision"]):
                    require(worker["metadata"]["uid"] == before[name]["metadata"]["uid"],
                            name + " Worker UID changed")
                    return True
                other = pair[0] if name == pair[1] else pair[1]
                require(ready(workers[other], "Available") and not workers[other]["status"].get("update"),
                        "concurrent replacement")
                if not order:
                    require(workers[other]["status"]["podRef"] == before[other]["status"]["podRef"],
                            "replacement out of order")
                return False

            for name in reversed(pair):
                if image or manual:
                    self.transition(before[name], image=image)
                wait(name + " replacement", changed, 450)
                order.append(name)
            wait("ordered rollout", lambda: self.settled(group))
            revision = self.get(resource)["status"]["currentRevision"]
            current = self.workers()
            for name in pair:
                status = current[name]["status"]
                require(status["currentRevision"] == revision and self.image(name) == (image or original),
                        name + " did not commit the new revision")
                if image:
                    require(status["nodeUID"] == before[name]["status"]["nodeUID"]
                            and any(i["dataClaimUID"] == status["dataClaimUID"] for i in self.history[-2:]),
                            name + " lost bootstrapped identity")
                else:
                    require(self.identity(current[name]) == self.identity(before[name]), name + " lost binding")
            self.record("rollout", order=order, revision=revision, image=image or original, drain=policy)
            self.traffic(pair[0], False)
        if manual:
            self.patch(resource, {"spec": {"updateStrategy": {"drainPolicy": "Automatic"}}})
            wait("restore automatic drain", lambda: self.settled(group))

    def rollback_unready(self):
        group = self.groups[1]
        peer, name = self.names[1:]
        before = self.workers()
        revision = before[name]["status"]["currentRevision"]
        resource = "workerset/" + group

        def gate(value):
            self.patch(resource, {"spec": {"template": {"spec": {"readinessGates": value}}}})

        def inspect():
            workers = self.workers()
            other = workers[peer]
            require(ready(other, "Available") and not other["status"].get("update")
                    and other["status"]["podRef"] == before[peer]["status"]["podRef"]
                    and other["status"]["currentRevision"] == revision, "failed rollout disrupted peer")
            worker = workers[name]
            require(worker["metadata"]["uid"] == before[name]["metadata"]["uid"], "Worker UID changed")
            return worker

        # No controller sets this readiness condition. The replacement can
        # obtain a startup permit and run, but never becomes PodReady.
        gate([{"conditionType": "acceptance.example.invalid/approved"}])

        def failed():
            worker = inspect()
            status = worker["status"]
            if not status.get("update", {}).get("targetGranted"):
                return False
            pod = self.get("pod/" + name)
            if not ready(pod, "ContainersReady"):
                return False
            uid = pod["metadata"]["uid"]
            require(uid != before[name]["status"]["podRef"]["uid"] and status["authorizedPodUID"] == uid
                    and self.identity(worker) == self.identity(before[name])
                    and not ready(pod) and not ready(worker, "Available")
                    and status["currentRevision"] == revision and worker["spec"]["revisionName"] != revision,
                    "unready target reported success")
            return uid

        blocked = wait("authorized unready replacement", failed, 450)
        self.record("rollout_blocked", name=name, pod=blocked, revision=revision)
        gate(None)

        def restored():
            worker = inspect()
            status = worker["status"]
            if not ready(worker, "Available") or status.get("update") or not self.settled(group):
                return False
            uid = status["podRef"]["uid"]
            require(uid != blocked and status["authorizedPodUID"] == uid
                    and self.identity(worker) == self.identity(before[name])
                    and status["currentRevision"] == worker["spec"]["revisionName"] == revision,
                    "rollback did not restore original revision")
            return uid

        replacement = wait("same-image rollback", restored, 450)
        self.traffic(name, False)
        self.record("rollout_restored", name=name, pod=replacement, revision=revision)

    def outage(self):
        args = self.args
        name = self.names[1]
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
            self.traffic(self.names[0], False)
            require(fenced(), "unavailable Node lost protection")
            self.record("node_unavailable", node=args.secondary, pod=pod, state="RecoveryBlocked")
        finally:
            power("start")
        wait("Node Ready", lambda: ready(self.get("node/" + args.secondary)), 180)
        wait("verified Worker stop", lambda: condition(self.get("worker/" + name), "Ready").get("reason")
             == "Maintenance" and not self.get("pod/" + name), 240)
        maintenance(None)
        wait("Worker recovered", lambda: self.settled(self.groups[1]))
        current = self.workers()
        for n in self.names[1:]:
            require(self.identity(before[n]) == self.identity(current[n]), n + " lost data identity")
        new = current[name]["status"]["podRef"]["uid"]
        require(new != pod, "maintenance did not replace the Pod")
        # Reuse the original API key and Bundle. Do not reinstall either after recovery.
        self.traffic(name, False)
        self.record("node_recovered", node=args.secondary, old=pod, new=new, **self.identity(current[name]))

    def retire(self):
        for group in reversed(self.groups):
            resource = "workerset/" + group
            self.denied("scale to zero", "delete", resource, "--wait=false")
            self.record("delete_blocked", group=group)

            def shrink(count):
                members = sorted((n for n in self.workers() if n.startswith(group + "-")), reverse=True)
                self.k("scale", resource, "--replicas=" + str(count))
                for name in members[:len(members) - count]:
                    self.transition(self.workers()[name], shrink=True)
                    wait(name + " retirement", lambda: name not in self.workers() and not self.get("pod/" + name))

            if group == self.groups[1]:
                name = self.names[-1]
                before = self.workers()[name]
                shrink(1)
                wait("one remaining", lambda: self.settled(group))
                self.k("scale", resource, "--replicas=2")
                wait("replacement after scale up", lambda: self.settled(group))
                worker = self.workers()[name]
                require(worker["metadata"]["uid"] != before["metadata"]["uid"], "Worker was reused")
                self.remember(worker)
                self.sdk()
            shrink(0)
            wait("scale to zero", lambda: condition(self.get(resource), "Ready").get("reason") == "ScaledToZero")
            self.k("delete", resource, "--wait=true", "--timeout=90s", timeout=100)
            self.record("deleted", group=group)

        require(not self.workers() and not self.get("pods")["items"], "Workers left after retirement")
        for identity in self.history:
            claim = self.get("pvc/" + identity["claim"])
            require(claim["status"]["phase"] == "Bound" and claim["metadata"]["uid"] == identity["dataClaimUID"]
                    and self.get("pv/" + claim["spec"]["volumeName"])["metadata"]["uid"] == identity["dataVolumeUID"],
                    "retained claim missing or rebound")
        self.record("retired", retained_claims=len(self.history))

    def run(self):
        self.provision()
        self.sdk()
        self.egress()
        self.failover()
        self.rollout()
        self.rollback_unready()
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
    p.add_argument("--retire-test-data", required=True, action="store_true",
                   help="authorize drain, seal, retirement and reinitialization of this run's test data")
    return p.parse_args()


if __name__ == "__main__":
    Suite(cli()).run()
