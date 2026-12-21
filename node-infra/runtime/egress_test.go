// SPDX-License-Identifier: Apache-2.0
package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestLinkStateDir(t *testing.T) {
	root := t.TempDir()
	if err := os.Symlink(root, filepath.Join(root, "linked")); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(root, "public"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(filepath.Join(root, "public"), 0755); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(root, "private"), 0700); err != nil {
		t.Fatal(err)
	}
	for _, suffix := range []string{"/private/", "/public/subdir", "/nested/connector.json", "/egress-link", "/nested/hosting/", "/nested//hosting", "/nested/./hosting", "/nested/with space"} {
		if err := validateLinkStateDir(root, root+suffix); err != nil {
			t.Fatal(suffix, err)
		}
	}
	for _, suffix := range []string{"", "/x/../dir", "/../another", "/linked/dir", "/public", "/connector.json", "/connector.json/sub", "//./egress-link.json/custom", "/egress-link.json", "/.lock", "/.lock/file", "/egress-0123456789abcdef0123456789abcdef.json/custom"} {
		if err := validateLinkStateDir(root, root+suffix); err == nil {
			t.Fatal(suffix, "accepted")
		}
	}
}

func TestEgressDeploymentMetadataUsesYAMLAndJSON(t *testing.T) {
	for _, input := range []string{
		"# gateway file\nname: local\nruntime_dir: /run/connector-egress/local\nareas: [{vni: 7}]\n",
		`{"name":"local","runtime_dir":"/run/connector-egress/local","areas":[{"vni":7}]}`,
		"Name: local\nRuntime_dir: /run/connector-egress/local\n",
	} {
		metadata, err := readEgressMetadata([]byte(input))
		if err != nil || metadata.Name != "local" || metadata.RuntimeDir != "/run/connector-egress/local" {
			t.Fatalf("metadata=%+v error=%v", metadata, err)
		}
	}
	metadata, err := readEgressMetadata([]byte("name: local\n"))
	if err != nil || metadata.Name != "local" || metadata.RuntimeDir != "" {
		t.Fatal(metadata, err)
	}
}

func TestBorrowedGatewayRequiresExternalInput(t *testing.T) {
	r := &record{Egress: &egressRecord{Link: &egressLink{GatewayNS: "egress"}}}
	if err := preflightGateway(r); err != nil {
		t.Fatal(err)
	}
	r.Egress.SharedInterfaces = []string{"out0"}
	for _, ns := range []namespace{{Name: "egress"}, {Name: "other", External: true}} {
		r.Namespaces = []namespace{ns}
		if err := preflightGateway(r); err == nil {
			t.Fatal("internal gateway accepted without provider namespace")
		}
	}
}
