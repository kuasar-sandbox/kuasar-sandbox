// SPDX-License-Identifier: Apache-2.0
package main

import (
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/kuasar-sandbox/connector/pkg/vswitch"
	"github.com/vishvananda/netlink"
	"golang.org/x/sys/unix"
)

func TestDescribeUsesSelectedNativeOverlay(t *testing.T) {
	dir := t.TempDir()
	base := filepath.Join(dir, "base.yaml")
	overlay := filepath.Join(dir, "instance.yaml")
	if err := os.WriteFile(base, []byte(`switch_name: old
switch_netns: old-switch
num_ports: 16
mac_addr: "02:00:00:00:00:01"
floating_ip_base: 100.100.96.0
transit_dev: net1
mgmt_extracts: [":old_m0:169.254.169.254/32"]
mgmt_services: ["169.254.169.254:80:127.0.0.1:19254"]
`), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(overlay, []byte(`switch_name: custom
switch_netns: custom-switch
port_netns: custom-ports
transit_dev: tenant-uplink
mgmt_extracts: ["custom-mgmt:metadata:169.254.169.254/32"]
`), 0600); err != nil {
		t.Fatal(err)
	}
	r, err := describe(base + ":" + overlay)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := describeForPrepare(base+":"+overlay, r.ConfigSHA256); err != nil {
		t.Fatal(err)
	}
	if _, err := describeForPrepare(base, r.ConfigSHA256); err == nil || !strings.Contains(err.Error(), "preflight") {
		t.Fatalf("accepted changed preflight: %v", err)
	}
	if r.SwitchName != "custom" || r.SwitchNetNS != "custom-switch" || r.Transit.Name != "tenant-uplink" {
		t.Fatalf("not the effective native configuration: %+v", r)
	}
	if len(r.Namespaces) != 3 || len(r.Management) != 1 || !r.Management[0].Loopback || r.Management[0].Device != "metadata" {
		t.Fatalf("lost native namespace/management input: %+v", r)
	}
	if len(r.ConfigSHA256) != 64 || r.State != "described" || r.MainNetNSInode != 0 {
		t.Fatalf("describe unexpectedly needs running instance state: %+v", r)
	}
	if len(r.Management[0].Addresses) != 1 || r.Management[0].Addresses[0] != "169.254.169.254/32" {
		t.Fatalf("missing local management VIP: %+v", r.Management)
	}
}

func TestDescribeReservesNamespaceOwnerName(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "switch.yaml")
	for _, key := range []string{"switch_netns", "port_netns", "mgmt_extracts"} {
		for _, name := range []string{".node-infra-owner", ".node-infra-owner-data", ".tenant"} {
			input := "switch_name: sw0\nnum_ports: 8\nmac_addr: 02:00:00:00:00:01\nfloating_ip_base: 100.100.96.0\n"
			if key != "switch_netns" {
				input += "switch_netns: sw0-switch\n"
			}
			value := name
			if key == "mgmt_extracts" {
				value = "[\"" + name + ":mgmt0:192.0.2.1/32\"]"
			}
			if err := os.WriteFile(p, []byte(input+key+": "+value+"\n"), 0600); err != nil {
				t.Fatal(err)
			}
			_, err := describe(p)
			if (err != nil) != (name == ".node-infra-owner") {
				t.Errorf("%s=%s: %v", key, name, err)
			}
		}
	}
}

func TestCleanupNamesCannotEscapeOwnedDirectory(t *testing.T) {
	for _, name := range []string{"", ".", "..", "/sys/fs/bpf", "a/../other", "with\nnewline", "two names"} {
		if safeName(name) == nil {
			t.Errorf("unsafe cleanup resource name accepted: %q", name)
		}
	}
	for _, name := range []string{"sw0-switch", "custom_switch.2", "tenant-net1"} {
		if err := safeName(name); err != nil {
			t.Errorf("valid resource name rejected: %v", err)
		}
	}
}

func TestDescribeBindsParsedBytes(t *testing.T) {
	dir := t.TempDir()
	base, path := filepath.Join(dir, "base"), filepath.Join(dir, "replace")
	if err := os.WriteFile(base, []byte(`switch_name: old
switch_netns: old-switch
port_netns: old-ports
num_ports: 16
mac_addr: "02:00:00:00:00:01"
floating_ip_base: 100.100.96.0
`), 0600); err != nil {
		t.Fatal(err)
	}
	a := []byte("transit_dev: net1\n")
	b := []byte("transit_dev: net2\n")
	if err := os.WriteFile(path, a, 0600); err != nil {
		t.Fatal(err)
	}
	input := base + ":" + path
	old, err := describe(input)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if err = unix.Mkfifo(path, 0600); err != nil {
		t.Fatal(err)
	}
	// Opening the FIFO for writing waits until the reader has opened A.
	// Replace its name with B before releasing A's bytes.
	done := make(chan error, 1)
	go func() {
		f, err := os.OpenFile(path, os.O_WRONLY, 0)
		if err == nil {
			defer f.Close()
			err = os.Remove(path)
			if err == nil {
				err = os.WriteFile(path, b, 0600)
			}
			if err == nil {
				_, err = f.Write(a)
			}
		}
		done <- err
	}()
	r, err := describe(input)
	if err != nil {
		t.Fatal(err)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if r.config == nil || r.config.TransitDev != "net1" || r.Transit.Name != "net1" || r.ConfigSHA256 != old.ConfigSHA256 {
		t.Errorf("mixed files: device=%s digest=%s wanted=%s", r.Transit.Name, r.ConfigSHA256, old.ConfigSHA256)
	}
	assertSwitchSnapshot(t, r, "net1")
	if _, err := describeForPrepare(input, r.ConfigSHA256); err == nil {
		t.Fatal("accepted a different dedicated device")
	}
}

func assertSwitchSnapshot(t *testing.T, r *record, want string) {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "input")
	if err := r.writeSwitchSnapshot(dir); err != nil {
		t.Fatal(err)
	}
	if err := r.writeSwitchSnapshot(dir); err == nil {
		t.Fatal("reused a previously published snapshot")
	}
	paths, err := nativeConfigPaths(dir)
	if err != nil {
		t.Fatal(err)
	}
	cfg, err := vswitch.LoadConfigFile(strings.Join(paths, ":"))
	if err != nil {
		t.Fatal(err)
	}
	if len(paths) != len(r.ConfigPaths) || cfg.TransitDev != want || cfg.TransitDevMode != r.config.TransitDevMode {
		t.Fatalf("wrong switch inputs: %v, device=%s mode=%s", paths, cfg.TransitDev, cfg.TransitDevMode)
	}
}

func TestSwitchSnapshotSurvivesSiteReplacement(t *testing.T) {
	for _, mode := range []string{"dedicated", "shared"} {
		t.Run(mode, func(t *testing.T) {
			dir := t.TempDir()
			write := func(name, data string) string {
				path := filepath.Join(dir, name)
				if err := os.WriteFile(path, []byte(data), 0600); err != nil {
					t.Fatal(err)
				}
				return path
			}
			base := write("base", "switch_name: sw0\nswitch_netns: sw0-switch\nnum_ports: 8\nmac_addr: '02:00:00:00:00:01'\nfloating_ip_base: 100.100.96.0\n")
			overlay := "transit_dev: fallback\n"
			if mode == "shared" {
				overlay += "transit_dev_mode: shared\n"
			}
			platform := write("z-platform", overlay)
			site := write("a-site", "transit_dev: wan0\n")
			input := strings.Join([]string{base, platform, site}, ":")
			r, err := describeDeployment(input, true)
			if err != nil {
				t.Fatal(err)
			}
			if err := os.Rename(write("new", "transit_dev: wan1\n"), site); err != nil {
				t.Fatal(err)
			}
			assertSwitchSnapshot(t, r, "wan0")
			if strings.Join(r.ConfigPaths, ":") != input {
				t.Fatal("snapshot replaced original deployment paths")
			}
			if _, err := describeForPrepare(input, r.ConfigSHA256); err == nil {
				t.Fatal("site drift accepted before first handoff")
			}
		})
	}
}

func TestPreparedDigestWithoutPendingDevice(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "vswitch.yaml")
	data := `switch_name: sw0
switch_netns: sw0-switch
num_ports: 8
mac_addr: "02:00:00:00:00:01"
floating_ip_base: 100.100.96.0
transit_dev: egress-tx
transit_dev_addr: 198.18.0.2/24:198.18.0.1
`
	if err := os.WriteFile(path, []byte(data), 0600); err != nil {
		t.Fatal(err)
	}
	r, err := describe(path)
	if err != nil {
		t.Fatal(err)
	}
	r.Schema = 1 // No host ownership file in this test.
	r.State = "prepared"
	// The sender address changes without changing device or namespace
	// identity. Both Gateway check and switch activation must reject it.
	changed := strings.Replace(data, "198.18.0.2", "198.18.0.3", 1)
	if err := os.WriteFile(path, []byte(changed), 0600); err != nil {
		t.Fatal(err)
	}
	for _, snapshot := range []string{"", filepath.Join(dir, "input")} {
		if err := checkConfiguration(r, path, false, snapshot); err == nil || !strings.Contains(err.Error(), "configuration changed") {
			t.Errorf("expected prepared digest mismatch, got %v", err)
		}
	}
}

func TestDedicatedTransitHandoff(t *testing.T) {
	r := &record{Transit: transit{Name: "net1", MAC: "02:00:00:00:00:01", OriginalIfindex: 42}}
	const expected = "42/02:00:00:00:00:01"
	if err := checkTransitHandoff(r, expected); err != nil {
		t.Fatal(err)
	}
	for _, invalid := range []string{"", "43/02:00:00:00:00:01", "42/02:00:00:00:00:02"} {
		if err := checkTransitHandoff(r, invalid); err == nil {
			t.Fatalf("accepted dedicated identity %q", invalid)
		}
	}
	if checkTransitHandoff(&record{}, expected) == nil || checkTransitHandoff(&record{}, "") != nil {
		t.Fatal("accepted unexpected dedicated handoff or required one without a device")
	}
}

func TestDedicatedTransitBeforeActivation(t *testing.T) {
	id := transit{Name: "net1", OriginalIfindex: 42, MAC: "02:00:00:00:00:01", Pending: true}
	link := &netlink.Dummy{LinkAttrs: netlink.LinkAttrs{Index: 42, Name: "net1", HardwareAddr: net.HardwareAddr{2, 0, 0, 0, 0, 1}}}
	if err := id.checkPending(link); err != nil {
		t.Fatal(err)
	}
	if err := verifyTransit(&record{Transit: id}, true); err != nil {
		t.Fatalf("cleanup waited for an unclaimed device: %v", err)
	}
	if err := id.checkPending(nil); err == nil {
		t.Fatal("missing device accepted")
	}
	for _, change := range []func(*netlink.Dummy){
		func(d *netlink.Dummy) { d.Name = "another" },
		func(d *netlink.Dummy) { d.Index++ },
		func(d *netlink.Dummy) { d.Flags |= net.FlagUp },
		func(d *netlink.Dummy) { d.HardwareAddr = net.HardwareAddr{2, 0, 0, 0, 0, 2} },
	} {
		device := *link
		change(&device)
		if err := id.checkPending(&device); err == nil || !strings.Contains(err.Error(), "before handoff") {
			t.Fatalf("did not reject changed device %+v: %v", device.LinkAttrs, err)
		}
	}
}

func TestSwitchReadinessAndCapacity(t *testing.T) {
	ready := vswitch.Condition{Type: vswitch.ConditionReady, Status: vswitch.ConditionTrue}
	missing := vswitch.Condition{Type: vswitch.ConditionTransitDeviceReady, Status: vswitch.ConditionFalse, Reason: "TCFilterMissing"}
	for _, tt := range []struct {
		conds      []vswitch.Condition
		used, free uint32
		want       string
	}{
		{nil, 1, 0, "Ready=True"},
		{[]vswitch.Condition{{Type: vswitch.ConditionReady, Status: vswitch.ConditionFalse}, missing}, 0, 1, "TCFilterMissing"},
		{[]vswitch.Condition{{Type: vswitch.ConditionReady, Status: vswitch.ConditionUnknown, Reason: "NamespaceNotFound"}}, 0, 0, "NamespaceNotFound"},
		{[]vswitch.Condition{ready}, 0, 0, "no provisioned capacity"},
		{[]vswitch.Condition{ready}, 1, 0, ""},
		{[]vswitch.Condition{ready}, 0, 1, ""},
	} {
		err := checkSwitchCapacity(&vswitch.StatusOutput{Conditions: tt.conds, PortsUsed: tt.used, PortsAvailable: tt.free})
		if (err == nil) != (tt.want == "") || err != nil && !strings.Contains(err.Error(), tt.want) {
			t.Errorf("want %q for %+v, got %v", tt.want, tt.conds, err)
		}
	}
}

func TestExternalInputHandoff(t *testing.T) {
	r := &record{Namespaces: []namespace{{Name: "switch"}, {Name: "gw", External: true, InputDevice: 7, InputInode: 123}}}
	expected := `{"gw":[7,123]}`
	if err := checkInputHandoff(r, expected); err != nil {
		t.Fatal(err)
	}
	for _, raw := range []string{"", `{}`, `{"gw":[7,124]}`, `{"gw":[8,123]}`, `{"old":[7,123]}`, `{"gw":[7,123],"extra":[1,2]}`} {
		if err := checkInputHandoff(r, raw); err == nil {
			t.Fatalf("accepted mismatched inputs %q", raw)
		}
	}
	r.Namespaces[1].External = false
	if checkInputHandoff(r, expected) == nil || checkInputHandoff(r, "") != nil {
		t.Fatal("external input removal not detected")
	}
}

func TestNativeConfigPaths(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "conf.d")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"20-site.yaml", ".draft.yaml", "10-base.yaml", "README"} {
		if err := os.WriteFile(filepath.Join(dir, name), nil, 0600); err != nil {
			t.Fatal(err)
		}
	}
	got, err := nativeConfigPaths(root)
	if err != nil || len(got) != 3 || filepath.Base(got[0]) != "vswitch.yaml" || filepath.Base(got[1]) != "10-base.yaml" || filepath.Base(got[2]) != "20-site.yaml" {
		t.Fatalf("paths=%v err=%v", got, err)
	}
	if err := os.WriteFile(filepath.Join(dir, "invalid:path.yaml"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := nativeConfigPaths(root); err == nil {
		t.Fatal("accepted ambiguous configuration path")
	}
}

func TestNamespaceReleaseTarget(t *testing.T) {
	base := t.TempDir()
	path := filepath.Join(base, "pin")
	create := func() {
		if err := os.WriteFile(path, nil, 0600); err != nil {
			t.Fatal(err)
		}
	}
	create()
	stamp, err := namespaceFile(unix.AT_FDCWD, path)
	if err != nil {
		t.Fatal(err)
	}
	r := &record{State: "releasing"}
	ns := namespace{Name: "pin", Inode: 123}
	if validateDetachedFile(r, ns, path) == nil {
		t.Fatal("accepted an unowned file")
	}
	ns.Release = &stamp
	if err := validateDetachedFile(r, ns, path); err != nil {
		t.Fatal(err)
	}
	if validateDetachedFile(&record{State: "prepared"}, ns, path) == nil {
		t.Fatal("accepted a file before release")
	}
	if err := os.Rename(path, path+".old"); err != nil {
		t.Fatal(err)
	}
	create()
	other, err := namespaceFile(unix.AT_FDCWD, path)
	if err != nil || other == stamp || validateDetachedFile(r, ns, path) == nil {
		t.Fatalf("replacement: %+v %v", other, err)
	}
	if err := os.WriteFile(path, []byte("unrelated"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := namespaceFile(unix.AT_FDCWD, path); err == nil {
		t.Fatal("accepted nonempty target")
	}
	if err := os.Symlink(path+".old", path+".link"); err != nil {
		t.Fatal(err)
	}
	if _, err := namespaceFile(unix.AT_FDCWD, path+".link"); err == nil {
		t.Fatal("accepted symlink")
	}
}
