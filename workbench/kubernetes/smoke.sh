#!/bin/bash
# Run inside the server. Optionally exercise an agent by its Node name.
set -euo pipefail
state=/var/lib/workbench-k3s
test -s "$state/node.json"
test -s /etc/rancher/k3s/k3s.yaml
node=${1:-$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["name"])' "$state/node.json")}
[[ $# -le 1 && "$node" =~ ^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$ ]]
k() { /usr/local/bin/k3s kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml "$@"; }
k wait --for=condition=Ready "node/$node" --timeout=120s
identity=$(k create -f - -o 'jsonpath={.metadata.name}{" "}{.metadata.uid}' <<'YAML'
apiVersion: v1
kind: Namespace
metadata:
  generateName: workbench-smoke-
YAML
)
read -r ns uid <<<"$identity"
cleanup() {
    [[ $(k get namespace "$ns" -o jsonpath='{.metadata.uid}') == "$uid" ]] || return 1
    k delete namespace "$ns" --timeout=120s
}
trap cleanup EXIT
k -n "$ns" create -f - <<'YAML'
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: data
spec:
  storageClassName: local-path
  accessModes: [ReadWriteOnce]
  resources:
    requests:
      storage: 64Mi
YAML
for step in write read; do
    k -n "$ns" create -f - <<YAML
apiVersion: v1
kind: Pod
metadata:
  name: $step
spec:
  restartPolicy: Never
  nodeSelector:
    kubernetes.io/hostname: "$node"
  containers:
  - name: probe
    image: rancher/mirrored-library-busybox:1.37.0
    imagePullPolicy: Never
    command: ["sh", "-ec", "nslookup kubernetes.default.svc.cluster.local && if [ $step = write ]; then echo $uid > /data/check; else grep -Fx $uid /data/check; fi"]
    volumeMounts:
    - name: data
      mountPath: /data
  volumes:
  - name: data
    persistentVolumeClaim:
      claimName: data
YAML
    if ! k -n "$ns" wait --for=jsonpath='{.status.phase}'=Succeeded "pod/$step" --timeout=120s; then
        k -n "$ns" get events
        k -n "$ns" logs "$step" || true
        exit 1
    fi
    [[ $(k -n "$ns" get pod "$step" -o jsonpath='{.spec.nodeName}') == "$node" ]]
    k -n "$ns" logs "$step"
    k -n "$ns" delete pod "$step" --timeout=45s
done
pv=$(k -n "$ns" get pvc data -o jsonpath='{.spec.volumeName}')
test -n "$pv"
k -n "$ns" delete pvc data --timeout=90s
k wait --for=delete "pv/$pv" --timeout=90s
cleanup
trap - EXIT
echo "Passed DNS and local volume lifecycle on $node"
