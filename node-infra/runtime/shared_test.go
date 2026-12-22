// SPDX-License-Identifier: Apache-2.0
package main

import (
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/kuasar-sandbox/connector/pkg/vswitch"
	"github.com/vishvananda/netlink"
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
		{"geneve-only", `{"eth0":{"up":true,"carrier":true,"geneve_interface":"p1","uplink_mtu":1350}}`, true},
		{"missing geneve MTU", `{"eth0":{"up":true,"carrier":true,"geneve_interface":"p1"}}`, false},
		{"geneve path failure", `{"eth0":{"up":true,"carrier":true,"geneve_interface":"p1","uplink_mtu":1350,"mtu_error":"route changed"}}`, false},
		{"missing expected uplink", `{}`, false},
		{"pool", `{"eth0/pool":{"up":true,"carrier":true,"pool_interface":"p0","uplink_mtu":1450}}`, true},
		{"missing borrowed link state", `{"eth0/pool":{"pool_interface":"p0","uplink_mtu":1450}}`, false},
		{"borrowed link down", `{"eth0/pool":{"up":false,"carrier":true,"uplink_mtu":1450}}`, false},
		{"peer disconnected", `{"eth0/pool":{"up":true,"carrier":false,"uplink_mtu":1450}}`, false},
		{"missing MTU", `{"eth0/pool":{"up":true,"carrier":true,"pool_interface":"p0"}}`, false},
		{"stale MTU", `{"eth0/pool":{"up":true,"carrier":true,"pool_interface":"p0","uplink_mtu":1450,"mtu_error":"route changed"}}`, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			raw := fmt.Sprintf(`{"pid":%d,"native_pid":%d,"configuration_generation":1,"interfaces":[{"up":true,"carrier":true}],"shared_uplinks":%s}`, pid, pid, tc.shared)
			if err := os.WriteFile(filepath.Join(dir, "status.json"), []byte(raw), 0600); err != nil {
				t.Fatal(err)
			}
			r.Egress.SharedInterfaces = []string{"eth0"}
			if tc.name == "dedicated" {
				r.Egress.SharedInterfaces = nil
			}
			err := egressReady(r)
			if (err == nil) != tc.healthy || (err != nil && !strings.Contains(err.Error(), "eth0")) {
				t.Fatalf("health: %v", err)
			}
		})
	}
}

func TestSharedEgressRecoverySchema(t *testing.T) {
	r := &record{Schema: 3, Generation: strings.Repeat("a", 32), Transit: transit{Name: "egress-tx"},
		Egress: &egressRecord{SharedInterfaces: []string{"out0"}, Link: &egressLink{GatewayNS: "egress"}}}
	if err := r.validateTransitRecord(); err != nil {
		t.Fatal(err)
	}
	if !sharedEgress(r) || !localEgress(r) || filepath.Base(sharedStatePath(r)) != "egress-"+r.Generation+".json" {
		t.Fatal("missing managed gateway journal")
	}
	other := *r.Egress
	other.SharedInterfaces = []string{"out1"}
	if sameEgress(r.Egress, &other) {
		t.Fatal("accepted a different shared interface")
	}
	for _, schema := range []int{1, 2} {
		r.Schema = schema
		if r.validateTransitRecord() == nil {
			t.Fatal("old schema with shared Egress")
		}
	}
	r.Schema = 3
	r.Egress.Link = nil
	if err := r.validateTransitRecord(); err != nil {
		t.Fatal(err)
	}
	r.Egress.SharedInterfaces = []string{"../out0"}
	if r.validateTransitRecord() == nil {
		t.Fatal("invalid shared interface accepted")
	}
}

func TestPreparedTransitAddressSelection(t *testing.T) {
	a, err := netlink.ParseAddr("198.18.0.1/24")
	if err != nil {
		t.Fatal(err)
	}
	b, err := netlink.ParseAddr("198.18.0.4/32")
	if err != nil {
		t.Fatal(err)
	}
	initial := selectedAddresses([]netlink.Addr{*a}, nil)
	changed := []netlink.Addr{*b, *a}
	if !slices.Equal(initial, []string{"198.18.0.1/24"}) || slices.Equal(initial, selectedAddresses(changed, nil)) {
		t.Fatal("auto mode ignored an additional address")
	}
	if !slices.Equal(initial, selectedAddresses(changed, a.IPNet)) {
		t.Fatal("fixed mode adopted another address")
	}
	if !slices.Equal(selectedAddresses(changed, nil), selectedAddresses([]netlink.Addr{*a, *b}, nil)) {
		t.Fatal("address order changed the selected set")
	}
}

func TestActiveTransitMatchesPreparedLeases(t *testing.T) {
	r := &record{SwitchName: "sw0", Shared: &sharedTransit{Name: "wan0", Addresses: []string{"198.18.0.1/24"}}}
	s := &vswitch.StatusOutput{TransitDevMode: "shared", TransitDev: "wan0", TransitDevAddresses: r.Shared.Addresses}
	// API startup may precede TAP provisioning. Readiness must still wait.
	if checkTransitLeases(r, s, false) != nil || checkTransitLeases(r, s, true) == nil {
		t.Fatal("unexpected readiness while provisioning ports")
	}
	s.Conditions = []vswitch.Condition{{Type: vswitch.ConditionReady, Status: vswitch.ConditionTrue}}
	if err := checkTransitLeases(r, s, true); err != nil {
		t.Fatal(err)
	}
	for _, got := range [][]string{nil, {"198.18.0.4/32"}, {"198.18.0.1/24", "198.18.0.4/32"}} {
		s.TransitDevAddresses = got
		for _, ready := range []bool{false, true} {
			if checkTransitLeases(r, s, ready) == nil {
				t.Fatalf("accepted active leases %v during readiness=%t", got, ready)
			}
		}
	}
}
