// SPDX-License-Identifier: Apache-2.0
package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/kuasar-sandbox/connector/pkg/egress"
	"github.com/kuasar-sandbox/connector/pkg/vswitch"
	"golang.org/x/sys/unix"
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
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	oldConfig, oldLink := egressConfigPath, egressLinkPath
	egressConfigPath, egressLinkPath = filepath.Join(root, "gateway.yaml"), filepath.Join(root, "link.json")
	t.Cleanup(func() { egressConfigPath, egressLinkPath = oldConfig, oldLink })
	r := &record{SwitchName: "sw", SwitchNetNS: "sw-ns", PortNetNS: "ports", Transit: transit{Name: "left"}}
	sw := &vswitch.Config{Name: r.SwitchName, SwitchNetNS: r.SwitchNetNS, TransitDev: r.Transit.Name, TransitAddrAuto: true, NumPorts: 8, GenevePortBase: 50000}
	write := func(path, contents string) {
		t.Helper()
		if err := os.WriteFile(path, []byte(contents), 0600); err != nil {
			t.Fatal(err)
		}
	}
	if g, err := describeEgress(r, sw, false); err != nil || g != nil {
		t.Fatal(g, err)
	}
	runtime := filepath.Join(root, "gateway")
	const policy = `interfaces:
  - {name: right, address: 198.18.0.1/24, mtu: 9000}
  - {name: out0, snat_ports: [40000-40063]}
  - {name: unused, address: 198.19.0.1/24, mtu: 9000}
attachments:
  - {name: sw, interface: right, peer: [198.18.0.2], locator: port, inner_mtu: 1500}
area_files: [area.yaml]
`
	write(egressConfigPath, "name: local\n"+policy)
	if _, err := describeEgress(r, sw, false); err == nil || !strings.Contains(err.Error(), "area.yaml") {
		t.Fatal("missing area accepted", err)
	}
	write(filepath.Join(root, "area.yaml"), `vni: 100
pools:
  - {name: public, interface: out0, max_connections: 64}
routes:
  - {destination: 0.0.0.0/0, pool: public}
`)
	g, err := describeEgress(r, sw, false)
	if err != nil || g.RuntimeDir != "/run/connector-egress/local" {
		t.Fatal(g, err)
	}
	// Independent dedicated interfaces share the primary namespace.
	conflict := strings.ReplaceAll(policy, "right", "left")
	write(egressConfigPath, "name: local\n"+conflict)
	for _, active := range []bool{false, true} {
		_, err := describeEgress(r, sw, active)
		if err == nil || !strings.Contains(err.Error(), "left") || !strings.Contains(err.Error(), "Gateway") || !strings.Contains(err.Error(), "Worker") {
			t.Errorf("accepted conflicting dedicated interface (active=%v): %v", active, err)
		}
	}
	for _, input := range []string{
		`{"name":"local","runtime_dir":"` + runtime + `","interfaces":[{"name":"out0","snat_ports":["40000-40063"]}],"area_files":["area.yaml"]}`,
		"# gateway file\nName: local\nRuntime_dir: " + runtime + "\n" + policy,
	} {
		write(egressConfigPath, input)
		g, err := describeEgress(r, sw, false)
		if err != nil || g.RuntimeDir != runtime || len(g.SharedInterfaces) != 1 || g.SharedInterfaces[0] != "out0" {
			t.Fatal(g, err)
		}
	}
	if err := os.Symlink(filepath.Join(root, "missing"), egressLinkPath); err != nil {
		t.Fatal(err)
	}
	if _, err := describeEgress(r, sw, false); err == nil || !strings.Contains(err.Error(), "link.json") {
		t.Fatal("broken link treated as independent Gateway", err)
	}
	if err := os.Remove(egressLinkPath); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name string
		mtu  int
		want string
	}{
		{"right", 8900, "MTU"},
		{"other-rx", 9000, "other-rx"},
		{"out0", 9000, "dedicated"},
		{"unused", 9000, "attachment"},
		{"right", 9000, ""},
	} {
		link := egressLink{Name: "local", GatewayNS: "gw", SwitchNS: r.SwitchNetNS, Switch: r.SwitchName, Transit: r.Transit.Name, Gateway: tc.name, MTU: tc.mtu, GatewayRuntimeDir: runtime}
		data, err := json.Marshal(link)
		if err != nil {
			t.Fatal(err)
		}
		write(egressLinkPath, string(data))
		g, err := describeEgress(r, sw, false)
		if tc.want != "" {
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Errorf("%+v: got %v", tc, err)
			}
		} else if err != nil || g.Link == nil || !g.AutoTransit || g.Link.MTU != tc.mtu {
			t.Errorf("%+v: got %+v, %v", tc, g, err)
		}
	}
	// A separate gateway namespace can have its own device called left.
	write(egressConfigPath, "name: local\nruntime_dir: "+runtime+"\n"+strings.Replace(policy, "name: unused", "name: left", 1))
	if g, err := describeEgress(r, sw, false); err != nil || g.Link == nil {
		t.Fatal("distinct namespace", err)
	}
	for _, tc := range []struct {
		ports string
		mtu   int
		want  string
	}{
		{"[6081]", 9000, "attachment"},
		{"[50000]", 9100, "MTU"},
		{"[50000]", 9000, ""},
		{"[50007]", 8900, ""},
		{"[49999-50001]", 0, ""},
	} {
		sw.TransitDevMTU, sw.TransitDevMTUAuto = tc.mtu, tc.mtu == 0
		write(egressConfigPath, "name: local\nruntime_dir: "+runtime+"\n"+strings.Replace(policy, "locator: port,", "locator: port, geneve_ports: "+tc.ports+",", 1))
		g, err := describeEgress(r, sw, false)
		if tc.want == "" && (err != nil || g.Link == nil) || tc.want != "" && (err == nil || !strings.Contains(err.Error(), tc.want)) {
			t.Errorf("%+v: %v", tc, err)
		}
	}
}

func TestLocalEgressRequiresSwitchReady(t *testing.T) {
	link := egress.LinkStatus{PairValid: true, SwitchRunning: true}
	for _, state := range []string{"True", "False", "Unknown", "", "True"} {
		link.SwitchConditions = nil
		if state != "" {
			link.SwitchConditions = []vswitch.Condition{{Type: vswitch.ConditionReady, Status: state}}
		}
		if err := localSwitchReady(link); (err == nil) != (state == "True") {
			t.Errorf("%q: %v", state, err)
		}
	}
	link.PairValid = false
	if localSwitchReady(link) == nil {
		t.Error("ready switch bypassed pair check")
	}
	link.PairValid = true
	link.SwitchConditions = []vswitch.Condition{{Type: vswitch.ConditionReady, Status: vswitch.ConditionFalse},
		{Type: vswitch.ConditionTransitDeviceReady, Status: vswitch.ConditionFalse, Reason: "TCFilterMissing"}}
	if err := localSwitchReady(link); err == nil || !strings.Contains(err.Error(), "TransitDeviceReady=False") || !strings.Contains(err.Error(), "TCFilterMissing") {
		t.Fatalf("lost the failed condition: %v", err)
	}
}

func TestLocalReceiverLease(t *testing.T) {
	var absent *receiverLease
	if absent.check("missing") == nil {
		t.Fatal("accepted missing confirmation")
	}
	rejected := receiverLease{Error: "incompatible attachment"}
	if err := rejected.check("missing"); err == nil || !strings.Contains(err.Error(), rejected.Error) {
		t.Fatal(err)
	}
	meta := &vswitch.SwitchMetadata{TransitDevAddr: "198.18.0.2/24", TransitDevNexthop: "198.18.0.1"}
	for _, tc := range []struct {
		addr, hop string
		ok        bool
	}{
		{"198.18.0.2/24", "198.18.0.1", true},
		{"198.18.0.3/24", "198.18.0.1", false},
		{"198.18.0.2/24", "198.18.0.4", false},
		{"", "", false},
	} {
		lease := receiverLease{Address: tc.addr, NextHop: tc.hop}
		if err := lease.match(meta); (err == nil) != tc.ok {
			t.Errorf("%+v: %v", tc, err)
		}
	}
}

func TestGatewayMountDoesNotCreatePaths(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "new", "gateway")
	if err := checkGatewayMounts(dir); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Lstat(filepath.Dir(dir)); !os.IsNotExist(err) {
		t.Fatal("created the planned runtime directory")
	}
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(root, "missing"), filepath.Join(dir, "owner.lock")); err != nil {
		t.Fatal(err)
	}
	if err := checkGatewayMounts(dir); err == nil {
		t.Fatal("accepted a symlink lock")
	}
	// sysfs may be writable on development machines. A read-only mount
	// must also reject missing descendants without probing by creation.
	var fs unix.Statfs_t
	if unix.Statfs("/sys", &fs) == nil && fs.Flags&unix.ST_RDONLY != 0 {
		if err := checkGatewayMounts("/sys/node-infra-missing/gateway"); err == nil || !strings.Contains(err.Error(), "read-only") {
			t.Fatal(err)
		}
	}
}

func TestFragmentOwner(t *testing.T) {
	worker := &sharedTransit{Name: "eth0", Index: 2, Addresses: []string{"192.0.2.1/24", "192.0.2.2/24"}}
	if err := checkFragmentOwner(nil, worker); err == nil || !strings.Contains(err.Error(), "one usable IPv4") {
		t.Fatal("ambiguous Gateway address", err)
	}
	for _, tc := range []struct {
		index    int
		address  string
		conflict bool
	}{
		{2, "192.0.2.2/24", true},
		{2, "192.0.2.1/32", true},
		{3, "192.0.2.2/24", false},
		{2, "192.0.2.3/24", false},
	} {
		gateway := &sharedTransit{Name: "out0", Index: tc.index, Addresses: []string{tc.address}}
		if err := checkFragmentOwner(nil, gateway); err != nil {
			t.Fatal("independent Gateway", err)
		}
		err := checkFragmentOwner(worker, gateway)
		if (err != nil) != tc.conflict || err != nil && !strings.Contains(err.Error(), "fragment reassembly") {
			t.Errorf("%+v: %v", tc, err)
		}
	}
}

func TestExternalGatewayPrimaryAlias(t *testing.T) {
	var current unix.Stat_t
	if err := unix.Stat("/proc/self/ns/net", &current); err != nil {
		t.Fatal(err)
	}
	r := &record{Egress: &egressRecord{Link: &egressLink{GatewayNS: "external"}}, Namespaces: []namespace{
		{Name: "external", External: true, InputDevice: current.Dev, InputInode: current.Ino},
	}}
	for _, shared := range [][]string{nil, {"out0"}} {
		r.Egress.SharedInterfaces = shared
		if err := preflightGateway(r); err == nil || !strings.Contains(err.Error(), "distinct network namespace") {
			t.Fatal("accepted primary alias", err)
		}
	}
	r.Egress.SharedInterfaces = nil
	r.Namespaces[0].InputInode++
	if err := preflightGateway(r); err != nil {
		t.Fatal(err)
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

func TestLocalLinkPreflight(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	runtimeDir := filepath.Join(root, "gateway")
	r := &record{SwitchName: "sw", SwitchNetNS: "sw-ns", PortNetNS: "ports", Transit: transit{Name: "left"}}
	valid := egressLink{Name: "local", GatewayNS: "gw", SwitchNS: r.SwitchNetNS, Switch: r.SwitchName, Transit: r.Transit.Name, Gateway: "right", MTU: 1500, GatewayRuntimeDir: runtimeDir}
	encode := func(c egressLink) []byte {
		t.Helper()
		data, err := json.Marshal(c)
		if err != nil {
			t.Fatal(err)
		}
		return data
	}
	link, err := parseLocalLink(r, encode(valid), root, runtimeDir)
	if err != nil || link.StateDir != filepath.Join(root, "egress-link") {
		t.Fatalf("default state: %+v %v", link, err)
	}
	alternate := bytes.Replace(encode(valid), []byte("gateway_netns"), []byte("Gateway_NetNS"), 1)
	canonical, err := parseLocalLink(r, alternate, root, runtimeDir)
	if err != nil || canonical.GatewayNS != valid.GatewayNS || !bytes.Contains(encode(*canonical), []byte(`"gateway_netns":"gw"`)) {
		t.Fatalf("canonical gateway: %+v %v", canonical, err)
	}
	if _, err := parseLocalLink(r, append([]byte(`{"gateway_netns":"gw",`), alternate[1:]...), root, runtimeDir); err == nil {
		t.Fatal("accepted duplicate gateway names")
	}
	for _, edit := range []func(*egressLink){
		func(c *egressLink) { c.Name = "_local" },
		func(c *egressLink) { c.Gateway = "abcdefghijklmnop" },
		func(c *egressLink) { c.GatewayNS = r.SwitchNetNS },
		func(c *egressLink) { c.GatewayNS = r.PortNetNS },
		func(c *egressLink) { c.Gateway = c.Transit },
		func(c *egressLink) { c.OwnerNS = "other" },
		func(c *egressLink) { c.GatewayRuntimeDir += "/other" },
		func(c *egressLink) { c.StateDir = filepath.Join(root, ".lock") },
	} {
		c := valid
		edit(&c)
		if _, err := parseLocalLink(r, encode(c), root, runtimeDir); err == nil {
			t.Errorf("accepted %+v", c)
		}
	}
	for _, raw := range [][]byte{append(encode(valid), '{', '}'), append([]byte(`{"bad":1,`), encode(valid)[1:]...), append([]byte(`{"name":"local",`), encode(valid)[1:]...)} {
		if _, err := parseLocalLink(r, raw, root, runtimeDir); err == nil {
			t.Errorf("accepted malformed link: %s", raw)
		}
	}
}

func TestCleanupImageRuntimeDirectory(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	data := filepath.Join(root, "data")
	if err = os.Mkdir(data, 0755); err != nil {
		t.Fatal(err)
	}
	if err = os.Chmod(data, 0755); err != nil {
		t.Fatal(err)
	}
	if err = run([]string{"check-cleanup-dir", data}); err == nil {
		t.Fatal("accepted public image directory")
	}
	if _, err = os.Stat(filepath.Join(data, "owner.lock")); !os.IsNotExist(err) {
		t.Fatal("created lock in rejected directory")
	}
	child := filepath.Join(data, "gw")
	for range 2 {
		if err = run([]string{"check-cleanup-dir", child}); err != nil {
			t.Fatal(err)
		}
	}
	lock, err := os.Open(filepath.Join(child, "owner.lock"))
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	if err = unix.Flock(int(lock.Fd()), unix.LOCK_EX|unix.LOCK_NB); err != nil {
		t.Fatal(err)
	}
	if err = checkCleanupDirectory(child); err == nil {
		t.Fatal("ignored held lock")
	}
	if err = os.MkdirAll(filepath.Join(data, "other", "owner.lock"), 0700); err != nil {
		t.Fatal(err)
	}
	if err = checkCleanupDirectory(filepath.Join(data, "other")); err == nil {
		t.Fatal("accepted directory as lock")
	}
}

func TestAutomaticTAPDeviceNames(t *testing.T) {
	sw := &vswitch.Config{Name: "sw0", SwitchNetNS: "switch", NumPorts: 128}
	for _, tc := range []struct {
		name string
		ok   bool
	}{
		{"sw0-t1", false}, {"sw0-t128", false}, {"sw0-t129", true}, {"sw0-t0", true}, {"sw0-t01", true}, {"sw0-n1", true}, {"sw0-t", true},
	} {
		sw.TransitDev = tc.name
		if err := checkTAPNames(sw); (err == nil) != tc.ok {
			t.Errorf("transit %s: %v", tc.name, err)
		}
	}
	sw.TransitDev = "sw0-t1"
	sw.TransitDevMode = "shared"
	if err := checkTAPNames(sw); err != nil {
		t.Fatal(err)
	}
	plane := &vswitch.MgmtExtract{NetNS: "other", Dev: "sw0-t1"}
	sw.MgmtExtracts = []*vswitch.MgmtExtract{plane}
	if err := checkTAPNames(sw); err != nil {
		t.Fatal(err)
	}
	plane.NetNS = sw.SwitchNetNS
	if err := checkTAPNames(sw); err == nil {
		t.Fatal("management device conflicts with TAP")
	}
}

func TestGatewayRuntimePaths(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	state := filepath.Join(root, "egress-link")
	validate := func(dir, state string) error {
		if state == "" {
			return validateGatewayPaths(root, dir, nil)
		}
		link := egressLink{Name: "local", GatewayNS: "gw", SwitchNS: "switch-ns", Switch: "sw", Transit: "left", Gateway: "right", MTU: 1500, StateDir: state, GatewayRuntimeDir: dir}
		return validateGatewayPaths(root, dir, &link)
	}
	if err := os.Symlink(root, filepath.Join(root, "linked")); err != nil {
		t.Fatal(err)
	}
	for _, pair := range []string{"", state} {
		for _, mount := range []string{namespaceRoot, bpfRoot} {
			for _, suffix := range []string{"", "//.", "/gw-data", "/a/b"} {
				if err := validate(mount+suffix, pair); err == nil {
					t.Errorf("accepted protected mount %s%s", mount, suffix)
				}
			}
			if err := validate(mount+"-node-infra-test", pair); err != nil {
				t.Error("adjacent path", err)
			}
		}
		if target, err := filepath.EvalSymlinks("/var/run"); err == nil && target == "/run" {
			if err := validate("/var//run/netns/./gw-data", pair); err == nil {
				t.Error("accepted alias of namespace mount")
			}
		}
	}
	for _, name := range []string{"connector.json", "connector.json/child", "egress-link.json", ".lock/child", "egress-0123456789abcdef0123456789abcdef.json/sub", "egress-link/state.json", "egress-link//./lock/x", "egress-link/lock", "linked/custom", "gateway/../other"} {
		if err := validate(root+"/"+name, state); err == nil {
			t.Errorf("accepted %s", name)
		}
	}
	if err := validate(filepath.Join(root, "connector.json"), ""); err == nil {
		t.Error("accepted future deployment record as runtime without local pair")
	}
	custom := filepath.Join(root, "site", "links")
	for _, name := range []string{"state.json", "lock"} {
		file := filepath.Join(custom, name)
		if got, err := runtimeBlocker(root, filepath.Join(file, "gateway"), custom); err != nil || got != file {
			t.Fatalf("custom pair requires %s, found %s", file, got)
		}
	}
	if err := validate(filepath.Join(custom, "gateway"), custom); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"owner.lock", "startup.conf", "pid", "status.json", "shared.json"} {
		if err := validate(state, filepath.Join(state, name, "child")); err == nil {
			t.Errorf("accepted nested state at %s", name)
		}
	}
	for _, name := range []string{"egress-link/service", "nested/connector.json", "egress-link2/state.json", "sibling", "egress-link"} {
		if err := validate(filepath.Join(root, name), state); err != nil {
			t.Error(name, err)
		}
	}
}

func TestGatewayOutputsMustBeReplaceable(t *testing.T) {
	dir := t.TempDir()
	for _, name := range []string{"startup.conf", "pid", "status.json"} {
		path := filepath.Join(dir, name)
		if err := os.Symlink("missing", path); err != nil {
			t.Fatal(err)
		}
		if err := checkGatewayMounts(dir); err == nil || !strings.Contains(err.Error(), name) {
			t.Fatalf("output %s: %v", name, err)
		}
		if err := os.Remove(path); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, nil, 0600); err != nil {
			t.Fatal(err)
		}
		if err := checkGatewayMounts(dir); err != nil {
			t.Fatal(err)
		}
	}
	// procfs provides an ordinary file with a different mount ID without
	// requiring privileged mount operations during unit tests.
	if err := checkGatewayOutput(dir, "/proc/version"); err == nil || !strings.Contains(err.Error(), "separate file mount") {
		t.Fatalf("foreign mount: %v", err)
	}
}
