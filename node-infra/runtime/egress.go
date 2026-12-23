// SPDX-License-Identifier: Apache-2.0
package main

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/kuasar-sandbox/connector/pkg/egress"
	"github.com/kuasar-sandbox/connector/pkg/vswitch"
	"github.com/vishvananda/netlink"
	"github.com/vishvananda/netns"
	"golang.org/x/sys/unix"
)

var egressConfigPath = "/etc/connector-egress/gateway.yaml"
var egressLinkPath = "/etc/connector-egress/link.json"

type egressLink = egress.LinkConfig
type egressRecord struct {
	SharedInterfaces []string    `json:"shared_interfaces,omitempty"`
	RuntimeDir       string      `json:"runtime_dir"`
	Link             *egressLink `json:"link,omitempty"`
	AutoTransit      bool        `json:"auto_transit,omitempty"`
}

// These files may not exist when the deployment preflight runs.
func reservedLinkComponent(name string) bool {
	switch name {
	case filepath.Base(recordPath), "egress-link.json", ".lock":
		return true
	}
	const prefix, suffix = "egress-", ".json"
	if !strings.HasPrefix(name, prefix) || !strings.HasSuffix(name, suffix) {
		return false
	}
	generation, err := hex.DecodeString(name[len(prefix) : len(name)-len(suffix)])
	return err == nil && len(generation) == 16
}

func linkRelativePath(root, dir string) (string, error) {
	rel, err := filepath.Rel(root, dir)
	if err != nil || !filepath.IsAbs(dir) || rel == "." || !filepath.IsLocal(rel) || strings.Contains(dir+"/", "/../") {
		return "", errors.New("local Egress state_dir must be inside the retained node recovery directory")
	}
	return rel, nil
}

// Keep the exact config spelling in the record. Inspect existing components
// before allowing prepare to create directories below the recovery root.
func validateLinkStateDir(root, dir string) error {
	rel, err := linkRelativePath(root, dir)
	if err != nil {
		return err
	}
	first, err := egress.PlannedChild(root, dir)
	if err != nil {
		return err
	}
	if reservedLinkComponent(first) {
		return fmt.Errorf("local Egress state_dir conflicts with reserved recovery file %s", first)
	}
	return checkPrivatePath(root, rel)
}

func checkPrivatePath(root, rel string) error {
	path := root
	for _, part := range strings.Split(rel, "/") {
		path = filepath.Join(path, part)
		info, err := os.Lstat(path)
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		if err != nil {
			return err
		}
		if !info.IsDir() {
			return errors.New("Egress directory must not traverse a symlink or file")
		}
		if path == filepath.Join(root, rel) {
			st, ok := info.Sys().(*syscall.Stat_t)
			if !ok || st.Uid != uint32(os.Geteuid()) || info.Mode().Perm()&0077 != 0 {
				return errors.New("Egress directory must be a private directory owned by the current user")
			}
		}
	}
	return nil
}

// Look up reserved files by directory identity as well as their spelling.
// The recovery root and runtime can be two mounts of a single directory.
func runtimeBlocker(root, dir, state string) (string, error) {
	first, err := egress.PlannedChild(root, dir)
	if err != nil {
		return "", err
	}
	if reservedLinkComponent(first) {
		return filepath.Join(root, first), nil
	}
	if state != "" {
		name, err := egress.PlannedChild(state, dir)
		if err != nil {
			return "", err
		}
		switch name {
		case "state.json", "lock":
			return filepath.Join(state, name), nil
		}
	}
	return "", nil
}

// Probe the effective mount without creating anything. A writable
// submount may sit below a read-only parent. The lock itself can also
// be a separate bind mount.
func checkGatewayMount(path string) error {
	for {
		var fs unix.Statfs_t
		err := unix.Statfs(path, &fs)
		if errors.Is(err, unix.ENOENT) && path != "/" {
			path = filepath.Dir(path)
			continue
		}
		if err != nil {
			return fmt.Errorf("Egress mount %s: %w", path, err)
		}
		if fs.Flags&unix.ST_RDONLY != 0 {
			return fmt.Errorf("Egress path %s is on a read-only mount", path)
		}
		return nil
	}
}

func checkGatewayOutput(directory, target string) error {
	var file, parent unix.Statx_t
	if err := unix.Statx(unix.AT_FDCWD, target, unix.AT_SYMLINK_NOFOLLOW, unix.STATX_MNT_ID|unix.STATX_TYPE, &file); errors.Is(err, unix.ENOENT) {
		return nil
	} else if err != nil {
		return fmt.Errorf("Egress output %s: %w", target, err)
	}
	if file.Mode&unix.S_IFMT != unix.S_IFREG {
		return fmt.Errorf("Egress output %s must be a regular file", target)
	}
	if err := unix.Statx(unix.AT_FDCWD, directory, 0, unix.STATX_MNT_ID, &parent); err != nil {
		return err
	}
	if file.Mask&parent.Mask&unix.STATX_MNT_ID == 0 {
		return fmt.Errorf("cannot verify mount of Egress output %s", target)
	}
	if file.Mnt_id != parent.Mnt_id {
		return fmt.Errorf("Egress output %s cannot be replaced on a separate file mount", target)
	}
	return nil
}

// Only the deployment view includes the actual runtime mounts.
// Outer cleanup probes its independent image view by opening the lock.
func checkGatewayMounts(dir string) error {
	if err := checkGatewayMount(dir); err != nil {
		return err
	}
	// The Gateway publishes these by renaming a temporary file in dir.
	// A bind-mounted target cannot be replaced, even if writable.
	for _, name := range []string{"startup.conf", "pid", "status.json"} {
		target := filepath.Join(dir, name)
		if err := checkGatewayOutput(dir, target); err != nil {
			return err
		}
	}
	lock := filepath.Join(dir, "owner.lock")
	if info, err := os.Lstat(lock); err == nil {
		if !info.Mode().IsRegular() {
			return errors.New("Egress owner.lock must be a regular file")
		}
		if err := checkGatewayMount(lock); err != nil {
			return err
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return nil
}

func validateGatewayPaths(root, dir string, link *egressLink) error {
	if !filepath.IsAbs(dir) || filepath.Clean(dir) == "/" || strings.Contains(dir+"/", "/../") {
		return errors.New("invalid Egress runtime_dir")
	}
	// Accept the standard /var/run alias while comparing future files
	// against their locations under /run. Other symlinks remain ambiguous.
	if rel, err := filepath.Rel("/var/run", dir); err == nil && filepath.IsLocal(rel) {
		if target, err := filepath.EvalSymlinks("/var/run"); err == nil && target == "/run" {
			dir = filepath.Join(target, rel)
		}
	}
	// The outer deployment can release these mounts only when empty.
	// Even a new, unrelated directory would strand the generation.
	dir = filepath.Clean(dir)
	for _, mount := range []string{namespaceRoot, bpfRoot} {
		name, err := egress.PlannedChild(mount, dir)
		if err != nil {
			return err
		}
		if name != "" {
			return fmt.Errorf("Egress runtime_dir overlaps reserved recovery mount %s", mount)
		}
	}
	path, err := runtimeBlocker(root, dir, "")
	if err != nil {
		return err
	}
	if path != "" {
		return fmt.Errorf("Egress runtime_dir conflicts with retained file %s", path)
	}
	if err := checkPrivatePath("/", strings.TrimPrefix(filepath.Clean(dir), "/")); err != nil {
		return err
	}
	if link == nil {
		return nil
	}
	// Compare the resolved paths without rewriting the saved config. The
	// selected Connector owns the validation of both sets of files.
	c := *link
	c.GatewayRuntimeDir = dir
	return c.ValidateForPrepare()
}

// The deployed serve command provisions TAPs independently of the
// Gateway process. Check the selected SDK's exact slot spelling here.
func checkTAPNames(sw *vswitch.Config) error {
	check := func(name string) error {
		digits := name[len(strings.TrimRight(name, "0123456789")):]
		if digits == "" {
			return nil
		}
		n, err := strconv.ParseUint(digits, 10, 32)
		if err == nil && n > 0 && n <= uint64(sw.NumPorts) && name == sw.TapDeviceName(int(n-1)) {
			return fmt.Errorf("device %q conflicts with automatic TAP provisioning in %s", name, sw.SwitchNetNS)
		}
		return nil
	}
	if sw.TransitDevMode != "shared" {
		if err := check(sw.TransitDev); err != nil {
			return err
		}
	}
	for _, me := range sw.MgmtExtracts {
		if me.NetNS == sw.SwitchNetNS {
			if err := check(me.Dev); err != nil {
				return err
			}
		}
	}
	return nil
}

// Only invoked inside a disposable image without the deployment's extra
// mounts. Probe the same directory and lock that outer cleanup will use.
func checkCleanupDirectory(dir string) error {
	if err := validateGatewayPaths(filepath.Dir(recordPath), dir, nil); err != nil {
		return err
	}
	if err := os.MkdirAll(dir, 0700); err != nil {
		return err
	}
	lock, err := os.OpenFile(filepath.Join(dir, "owner.lock"), os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0600)
	if err != nil {
		return err
	}
	defer lock.Close()
	info, err := lock.Stat()
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() {
		return errors.New("invalid Gateway owner.lock in cleanup image")
	}
	return syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
}

func describeEgress(r *record, sw *vswitch.Config, active bool) (*egressRecord, error) {
	// Only absent files are optional. An unreadable link must not silently
	// switch the deployment to an independent Gateway.
	_, err := os.Lstat(egressLinkPath)
	noLink := errors.Is(err, os.ErrNotExist)
	if err != nil && !noLink {
		return nil, err
	}
	if _, err := os.Lstat(egressConfigPath); errors.Is(err, os.ErrNotExist) {
		if !noLink {
			return nil, errors.New("local Egress link requires gateway.yaml")
		}
		return nil, nil
	} else if err != nil {
		return nil, err
	}
	gateway, err := egress.LoadConfig(egressConfigPath)
	if err != nil {
		return nil, fmt.Errorf("Egress configuration: %w", err)
	}
	result := &egressRecord{RuntimeDir: gateway.RuntimeDir, SharedInterfaces: gateway.SharedInterfaces()}
	stateRoot := filepath.Dir(recordPath)
	if noLink {
		// Only an independent Gateway uses the Worker's primary namespace.
		// A local pair can have identically named links in separate namespaces.
		if name := r.Transit.Name; name != "" && !slices.Contains(result.SharedInterfaces, name) {
			for _, iface := range gateway.Interfaces {
				if iface.Name == name {
					return nil, fmt.Errorf("Worker Transit and Gateway both require exclusive use of %s in the primary namespace", name)
				}
			}
		}
		if err := validateGatewayPaths(stateRoot, result.RuntimeDir, nil); err != nil {
			return nil, err
		}
		return result, nil
	}
	data, err := os.ReadFile(egressLinkPath)
	if err != nil {
		return nil, err
	}
	result.Link, err = parseLocalLink(r, data, stateRoot, result.RuntimeDir)
	if err != nil {
		return nil, err
	}
	result.AutoTransit = sw.TransitAddrAuto
	receiver := egress.LocalReceiver{Link: *result.Link, Switch: sw}
	validate := receiver.Validate
	if active {
		validate = receiver.ValidateActive
	}
	if err := validate(gateway); err != nil {
		return nil, err
	}
	return result, nil
}

func parseLocalLink(r *record, data []byte, stateRoot, runtimeDir string) (*egressLink, error) {
	var link egressLink
	if !json.Valid(data) {
		return nil, errors.New("local Egress requires a single link.json object")
	}
	if err := egress.Decode(bytes.NewReader(data), &link); err != nil {
		return nil, err
	}
	if r.Shared != nil || link.OwnerNS != "" || link.Switch != r.SwitchName || link.SwitchNS != r.SwitchNetNS || link.Transit != r.Transit.Name {
		return nil, errors.New("local Egress must use the retained primary owner and selected switch/transit")
	}
	if link.GatewayNS == r.PortNetNS {
		return nil, errors.New("Gateway and port namespaces must be distinct")
	}
	if link.StateDir == "" {
		link.StateDir = filepath.Join(stateRoot, "egress-link")
	}
	if err := validateLinkStateDir(stateRoot, link.StateDir); err != nil {
		return nil, err
	}
	if link.GatewayRuntimeDir != runtimeDir {
		return nil, errors.New("local Egress runtime directory mismatch")
	}
	if err := validateGatewayPaths(stateRoot, runtimeDir, &link); err != nil {
		return nil, err
	}
	return &link, nil
}

type sharedLinkStatus struct {
	Up      bool   `json:"up"`
	Carrier bool   `json:"carrier"`
	MTU     int    `json:"uplink_mtu"`
	Error   string `json:"mtu_error"`
}

func (s sharedLinkStatus) check(name string) error {
	if !s.Up || !s.Carrier {
		return fmt.Errorf("shared Egress %s has no active uplink", name)
	}
	if s.MTU < 68 || s.Error != "" {
		return fmt.Errorf("shared Egress %s has no confirmed path MTU: %s", name, s.Error)
	}
	return nil
}

func sharedEgress(r *record) bool {
	return r.Egress != nil && len(r.Egress.SharedInterfaces) > 0
}
func sharedStatePath(r *record) string {
	return filepath.Join(filepath.Dir(recordPath), "egress-"+r.Generation+".json")
}

// Run the selected image's Connector in the actual borrowed namespace.
// External cleanup may have no configuration or previous /run directory.
func sharedEgressCommand(r *record, operation string) error {
	if !sharedEgress(r) {
		return nil
	}
	args := []string{connector, "egress", "shared", operation, "--state", sharedStatePath(r)}
	if operation != "cleanup" {
		args = append(args, "--config", egressConfigPath)
	}
	if localEgress(r) {
		args = append([]string{"ip", "netns", "exec", r.Egress.Link.GatewayNS}, args...)
	}
	return execute(args[0], args[1:]...)
}

func sameEgress(a, b *egressRecord) bool { return reflect.DeepEqual(a, b) }
func localEgress(r *record) bool         { return r.Egress != nil && r.Egress.Link != nil }
func savedEgressLink(r *record) (string, error) {
	path := filepath.Join(filepath.Dir(recordPath), "egress-link.json")
	data, err := json.Marshal(r.Egress.Link)
	if err != nil {
		return "", err
	}
	// This is a node deployment ownership record, never a gateway policy source.
	if err = os.WriteFile(path, data, 0600); err != nil {
		return "", err
	}
	return path, nil
}

// An older prepare could publish outer handles before a config or path
// error prevented creation of a pair. Never discard a real pair record.
func blockedInitialPair(r *record) (bool, error) {
	if r.Schema < 2 || r.Egress.Link.StateDir == "" || (r.State != "preparing" && r.State != "releasing" && r.State != "stopped") ||
		r.Transit.MAC != "" || r.Transit.OriginalIfindex != 0 {
		return false, nil
	}
	root := filepath.Dir(recordPath)
	rel, err := linkRelativePath(root, r.Egress.Link.StateDir)
	if err != nil {
		return false, err
	}
	first, _, _ := strings.Cut(rel, "/")
	link := *r.Egress.Link
	if link.Validate() != nil {
		if err := validateLinkStateDir(root, link.StateDir); err != nil {
			return false, err
		}
		if _, err := os.Lstat(filepath.Join(link.StateDir, "state.json")); !errors.Is(err, os.ErrNotExist) {
			return false, errors.New("cannot confirm absence of invalid local pair state")
		}
		if safeName(link.GatewayNS) != nil || safeName(link.Gateway) != nil || link.OwnerNS != "" || link.Switch != r.SwitchName || link.SwitchNS != r.SwitchNetNS || link.Transit != r.Transit.Name {
			return false, errors.New("invalid saved local Egress identity")
		}
	} else {
		if !reservedLinkComponent(first) {
			return false, nil
		}
		info, err := os.Lstat(filepath.Join(root, first))
		if errors.Is(err, os.ErrNotExist) {
			return false, nil
		}
		if err != nil {
			return false, err
		}
		if info.IsDir() {
			return false, nil
		}
		if !info.Mode().IsRegular() {
			return false, errors.New("unexpected type for reserved local Egress path")
		}
	}
	if _, err := os.Lstat(filepath.Join(bpfRoot, r.SwitchName)); !errors.Is(err, os.ErrNotExist) {
		return false, errors.New("cannot confirm absence of the local switch")
	}
	main, moved, h, err := lookupTransit(r)
	if h != nil {
		defer h.Close()
	}
	if err != nil {
		return false, err
	}
	if main != nil || moved != nil {
		return false, errors.New("unexpected local transit during initial recovery")
	}
	ns, err := netns.GetFromName(r.Egress.Link.GatewayNS)
	if errors.Is(err, os.ErrNotExist) {
		return true, nil
	}
	if err != nil {
		return false, err
	}
	defer ns.Close()
	peer, err := netlink.NewHandleAt(ns)
	if err != nil {
		return false, err
	}
	defer peer.Close()
	_, err = peer.LinkByName(r.Egress.Link.Gateway)
	var missing netlink.LinkNotFoundError
	if !errors.As(err, &missing) {
		return false, errors.New("cannot confirm absence of local Gateway endpoint")
	}
	return true, nil
}

// Outer cleanup already holds the deployment lock and has verified
// consumer shutdown. Only this generation's own regular file can make
// the gateway runtime impossible. Missing paths and real directories
// go through ordinary uninstall, including its gateway lock.
func retainedRuntimeConflict(r *record) (*os.File, error) {
	link := r.Egress.Link
	if link.GatewayRuntimeDir != r.Egress.RuntimeDir {
		return nil, errors.New("saved Gateway runtime differs from the link")
	}
	root := filepath.Dir(recordPath)
	path, err := runtimeBlocker(root, link.GatewayRuntimeDir, link.StateDir)
	if err != nil {
		return nil, err
	}
	if path == "" {
		return nil, nil
	}
	if err := validateLinkStateDir(root, link.StateDir); err != nil {
		return nil, err
	}
	info, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) || (err == nil && info.IsDir()) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() {
		return nil, errors.New("unexpected file type at gateway runtime")
	}
	switch path {
	case recordPath, filepath.Join(root, "egress-link.json"), filepath.Join(root, ".lock"),
		filepath.Join(link.StateDir, "state.json"), filepath.Join(link.StateDir, "lock"):
	case sharedStatePath(r):
		if !sharedEgress(r) {
			return nil, errors.New("unexpected shared gateway state")
		}
	default:
		return nil, errors.New("gateway runtime conflicts with a different generation")
	}
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	if current, err := f.Stat(); err != nil || !os.SameFile(info, current) {
		f.Close()
		return nil, errors.New("gateway runtime conflict changed")
	}
	return f, nil
}

func egressLinkCommand(r *record, operation string) error {
	if operation == "uninstall" {
		if blocked, err := blockedInitialPair(r); err != nil || blocked {
			return err
		}
		if r.Schema >= 2 && r.State == "releasing" {
			blocker, err := retainedRuntimeConflict(r)
			if err != nil {
				return err
			}
			if blocker != nil {
				defer blocker.Close()
				return egress.UninstallLinkWithBlockedRuntime(*r.Egress.Link, blocker)
			}
		}
	}
	path, err := savedEgressLink(r)
	if err != nil {
		return err
	}
	return execute(connector, "egress", "link", operation, "--config", path)
}
func verifyEgressLink(r *record) error {
	if !localEgress(r) || r.State == "releasing" {
		return nil
	}
	if blocked, err := blockedInitialPair(r); err != nil || blocked {
		return err
	}
	if _, err := os.Stat(filepath.Join(r.Egress.Link.StateDir, "state.json")); errors.Is(err, os.ErrNotExist) && r.State == "preparing" {
		return nil
	}
	// Health and configuration checks can overlap. Use the in-memory
	// record so neither check rewrites the deployment command's input.
	if _, err := egress.CheckLink(*r.Egress.Link); err != nil {
		return fmt.Errorf("local Egress ownership: %w", err)
	}
	return nil
}

type receiverLease struct {
	Address string `json:"address"`
	NextHop string `json:"next_hop"`
	Error   string `json:"error"`
}

func localSwitchReady(link egress.LinkStatus) error {
	if !link.PairValid || !link.SwitchRunning || link.RecoveryRequired {
		return errors.New("local Egress wiring requires recovery")
	}
	return switchReady(&vswitch.StatusOutput{Conditions: link.SwitchConditions})
}

func switchReady(status *vswitch.StatusOutput) error {
	if !status.IsReady() {
		reasons := status.GetNotReadyReasons()
		if reasons == "" {
			reasons = "Ready=True not reported"
		}
		for _, c := range status.Conditions {
			if c.Status != vswitch.ConditionTrue && c.Reason != "" {
				reasons += fmt.Sprintf(" (%s: %s)", c.Type, c.Reason)
			}
		}
		return fmt.Errorf("switch not ready: %s", reasons)
	}
	return nil
}

// Compare the accepted Gateway generation with the lease currently
// pinned by the switch. A rejected reload leaves unaccepted rules on
// disk, and a recent status can still describe a previous switch.
func (lease *receiverLease) check(name string) error {
	if lease == nil {
		return errors.New("Gateway has not confirmed the local Egress lease")
	}
	if lease.Error != "" {
		return fmt.Errorf("local Egress lease: %s", lease.Error)
	}
	sw, err := vswitch.Open(name)
	if err != nil {
		return err
	}
	defer sw.Close()
	return lease.match(sw.Metadata())
}

func (lease *receiverLease) match(meta *vswitch.SwitchMetadata) error {
	if lease.Address == "" || lease.NextHop == "" || lease.Address != meta.TransitDevAddrStr() || lease.NextHop != meta.TransitDevNexthopStr() {
		return errors.New("Gateway confirmation does not match the current local Egress lease")
	}
	return nil
}

func egressReady(r *record) error {
	if r.Egress == nil {
		return nil
	}
	var status struct {
		Lease      *receiverLease              `json:"local_receiver_lease"`
		PID        int                         `json:"pid"`
		NativePID  int                         `json:"native_pid"`
		Generation uint64                      `json:"configuration_generation"`
		Disabled   map[string]bool             `json:"disabled_interfaces"`
		Shared     map[string]sharedLinkStatus `json:"shared_uplinks"`
		Interfaces []struct {
			Up      bool `json:"up"`
			Carrier bool `json:"carrier"`
		} `json:"interfaces"`
	}
	path := filepath.Join(r.Egress.RuntimeDir, "status.json")
	info, err := os.Stat(path)
	if err != nil {
		return err
	}
	if time.Since(info.ModTime()) > 5*time.Second {
		return errors.New("Egress status is stale")
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	if err = json.Unmarshal(data, &status); err != nil {
		return err
	}
	output, err := exec.Command("systemctl", "show", "connector-egress.service", "--property=MainPID", "--value").Output()
	if err != nil {
		return err
	}
	pid, err := strconv.Atoi(strings.TrimSpace(string(output)))
	if err != nil || pid <= 1 || pid != status.PID || status.NativePID <= 1 || status.Generation == 0 || len(status.Interfaces) == 0 {
		return errors.New("Egress has no current configured data plane")
	}
	if err = syscall.Kill(status.NativePID, 0); err != nil {
		return err
	}
	for name, disabled := range status.Disabled {
		if disabled {
			return fmt.Errorf("Egress interface %s requires controlled recovery", name)
		}
	}
	for _, name := range r.Egress.SharedInterfaces {
		_, geneve := status.Shared[name]
		_, pool := status.Shared[name+"/pool"]
		if !geneve && !pool {
			return fmt.Errorf("missing shared Egress status for %s", name)
		}
	}
	for name, s := range status.Shared {
		if err := s.check(name); err != nil {
			return err
		}
	}
	for _, port := range status.Interfaces {
		if !port.Up || !port.Carrier {
			return errors.New("Egress interface is unavailable")
		}
	}
	if localEgress(r) {
		link, err := egress.CheckLink(*r.Egress.Link)
		if err != nil {
			return err
		}
		if err := localSwitchReady(link); err != nil {
			return err
		}
		if r.Egress.AutoTransit || status.Lease != nil {
			return status.Lease.check(r.SwitchName)
		}
	}
	return nil
}

// Refuse to destroy a Pool owner's devices when the gateway namespace was
// created by this deployment. Borrowed gateway namespaces retain their owner.
func egressNamespaceEmpty(r *record) error {
	if !localEgress(r) {
		return nil
	}
	for _, ns := range r.Namespaces {
		if ns.Name != r.Egress.Link.GatewayNS || ns.External {
			continue
		}
		handle, err := netns.GetFromName(ns.Name)
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		if err != nil {
			return err
		}
		defer handle.Close()
		links, err := netlink.NewHandleAt(handle)
		if err != nil {
			return err
		}
		defer links.Close()
		devices, err := links.LinkList()
		if err != nil {
			return err
		}
		for _, device := range devices {
			if device.Attrs().Name != "lo" {
				return fmt.Errorf("gateway namespace still contains Pool-owned device %s", device.Attrs().Name)
			}
		}
	}
	return nil
}
