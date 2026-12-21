// SPDX-License-Identifier: Apache-2.0
package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestBorrowedTransitIsNotLegacyHandoff(t *testing.T) {
	path := filepath.Join(t.TempDir(), "vswitch.yaml")
	raw := `switch_name: sw0
switch_netns: sw0-switch
num_ports: 8
mac_addr: "02:00:00:00:00:01"
floating_ip_base: 100.100.96.0
transit_dev: uplink0
transit_dev_mode: shared
`
	if err := os.WriteFile(path, []byte(raw), 0600); err != nil {
		t.Fatal(err)
	}
	r, err := describe(path)
	if err != nil {
		t.Fatal(err)
	}
	if r.Schema != 3 || r.Shared == nil || r.Shared.Name != "uplink0" || r.Transit != (transit{}) {
		t.Fatalf("unsafe descriptor: %+v", r)
	}
	if r.validateTransitRecord() == nil {
		t.Fatal("unobserved descriptor accepted as an applied record")
	}
	r.Shared.Index = 3
	r.Shared.MAC = "02:00:00:00:00:01"
	r.Shared.Addresses = []string{"198.18.0.1/32"}
	if err = r.validateTransitRecord(); err != nil {
		t.Fatal(err)
	}
	// A borrowed device is never looked up or moved for return.
	if err = verifyTransit(r, true); err != nil {
		t.Fatal(err)
	}
	other := *r
	other.Shared = &sharedTransit{Name: "other"}
	if sameTransit(&other, r) {
		t.Fatal("accepted a different uplink")
	}
	for _, schema := range []int{1, 2} {
		other := *r
		other.Schema = schema
		if other.validateTransitRecord() == nil {
			t.Fatal("accepted shared fields on an old generation")
		}
		other.Shared = nil
		other.Transit.Name = r.Shared.Name
		if sameTransit(&other, r) || other.validateTransitRecord() != nil {
			t.Fatal("mixed old and borrowed lifecycles")
		}
	}
	other = *r
	other.Transit.Name = "uplink0"
	if other.validateTransitRecord() == nil {
		t.Fatal("accepted a legacy return device on borrowed generation")
	}
	other = *r
	other.Shared = nil
	if other.validateTransitRecord() == nil {
		t.Fatal("schema 3 without a borrowed uplink")
	}
}

func TestSharedPoolHealth(t *testing.T) {
	dir := t.TempDir()
	r := &record{Egress: &egressRecord{RuntimeDir: dir}}
	pid := os.Getpid()
	if err := os.WriteFile(filepath.Join(dir, "systemctl"), []byte(fmt.Sprintf("#!/bin/sh\necho %d\n", pid)), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", dir)
	for _, tc := range []struct {
		name, shared string
		healthy      bool
	}{
		{"dedicated", `{}`, true},
		{"geneve-only", `{"eth0":{"geneve_interface":"p1"}}`, true},
		{"pool", `{"eth0/pool":{"pool_interface":"p0","uplink_mtu":1450}}`, true},
		{"missing MTU", `{"eth0/pool":{"pool_interface":"p0"}}`, false},
		{"stale MTU", `{"eth0/pool":{"pool_interface":"p0","uplink_mtu":1450,"mtu_error":"route changed"}}`, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			raw := fmt.Sprintf(`{"pid":%d,"native_pid":%d,"configuration_generation":1,"interfaces":[{"up":true,"carrier":true}],"shared_uplinks":%s}`, pid, pid, tc.shared)
			if err := os.WriteFile(filepath.Join(dir, "status.json"), []byte(raw), 0600); err != nil {
				t.Fatal(err)
			}
			err := egressReady(r)
			if (err == nil) != tc.healthy || (err != nil && !strings.Contains(err.Error(), "eth0/pool")) {
				t.Fatalf("health: %v", err)
			}
		})
	}
}
