#!/bin/sh
# Run from a writable Piloter checkout in an ordinary offline build instance.
set -eu
assets=/opt/workbench/kubernetes
cmp go.mod "$assets/go.mod"
cmp go.sum "$assets/go.sum"
export GOPROXY="file://$assets/goproxy" GOTOOLCHAIN=local GOWORK=off GOENV=off
export PILOT_GATEWAY_CRD="$assets/route.yaml"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
tar -xzf "$assets/envtest.tgz" -C "$tmp"
export KUBEBUILDER_ASSETS="$tmp/controller-tools/envtest"
go mod download
go mod verify
go mod tidy -diff
make build node-bundle
make test
test/setup.sh ./bin/pilot-ctl
