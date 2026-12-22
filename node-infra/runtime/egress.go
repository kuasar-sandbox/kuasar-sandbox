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
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/kuasar-sandbox/connector/pkg/egress"
	"github.com/vishvananda/netlink"
	"github.com/vishvananda/netns"
	"gopkg.in/yaml.v3"
)

var egressConfigPath = "/etc/connector-egress/gateway.yaml"
var egressLinkPath = "/etc/connector-egress/link.json"

type egressLink = egress.LinkConfig
type egressRecord struct {
	SharedInterfaces []string    `json:"shared_interfaces,omitempty"`
	RuntimeDir       string      `json:"runtime_dir"`
	Link             *egressLink `json:"link,omitempty"`
}

type egressMetadata struct {
	Name       string `json:"name"`
	RuntimeDir string `json:"runtime_dir"`
}

// Read only deployment metadata after the selected Connector CLI validates the
// entire policy. Local link validation uses the same selected Go package.
func readEgressMetadata(data []byte) (egressMetadata, error) {
	var values map[string]any
	var result egressMetadata
	if err := yaml.NewDecoder(bytes.NewReader(data)).Decode(&values); err != nil {
		return result, err
	}
	normalized, err := json.Marshal(values)
	if err != nil {
		return result, err
	}
	err = json.Unmarshal(normalized, &result)
	return result, err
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
	first, _, _ := strings.Cut(rel, "/")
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

// The first relative component is significant even if neither the
// directory nor its future files exist yet.
func firstChild(parent, dir string) string {
	rel, err := filepath.Rel(parent, dir)
	if err != nil || rel == "." || !filepath.IsLocal(rel) {
		return ""
	}
	first, _, _ := strings.Cut(rel, "/")
	return first
}

func runtimeBlocker(root, dir, state string) string {
	if first := firstChild(root, dir); reservedLinkComponent(first) {
		return filepath.Join(root, first)
	}
	if state != "" {
		switch firstChild(state, dir) {
		case "state.json":
			return filepath.Join(state, "state.json")
		case "lock":
			return filepath.Join(state, "lock")
		}
	}
	return ""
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
		if dir == mount || firstChild(mount, dir) != "" {
			return fmt.Errorf("Egress runtime_dir overlaps reserved recovery mount %s", mount)
		}
	}
	if path := runtimeBlocker(root, dir, ""); path != "" {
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

func describeEgress(r *record) (*egressRecord, error) {
	data, err := os.ReadFile(egressConfigPath)
	if errors.Is(err, os.ErrNotExist) {
		if _, err := os.Stat(egressLinkPath); !errors.Is(err, os.ErrNotExist) {
			return nil, errors.New("local Egress link requires gateway.yaml")
		}
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	// The selected Connector parser remains the schema authority.
	output, err := exec.Command(connector, "egress", "validate", "--config", egressConfigPath).CombinedOutput()
	if err != nil {
		return nil, fmt.Errorf("Egress configuration: %w: %s", err, output)
	}
	var validated struct {
		Valid            bool     `json:"valid"`
		SharedInterfaces []string `json:"shared_interfaces"`
	}
	if err := json.Unmarshal(output, &validated); err != nil || !validated.Valid {
		return nil, errors.New("invalid Egress validation result")
	}
	gateway, err := readEgressMetadata(data)
	if err != nil {
		return nil, err
	}
	if gateway.RuntimeDir == "" {
		gateway.RuntimeDir = filepath.Join("/run/connector-egress", gateway.Name)
	}
	result := &egressRecord{RuntimeDir: gateway.RuntimeDir, SharedInterfaces: validated.SharedInterfaces}
	stateRoot := filepath.Dir(recordPath)
	data, err = os.ReadFile(egressLinkPath)
	if errors.Is(err, os.ErrNotExist) {
		if err := validateGatewayPaths(stateRoot, result.RuntimeDir, nil); err != nil {
			return nil, err
		}
		return result, nil
	}
	if err != nil {
		return nil, err
	}
	result.Link, err = parseLocalLink(r, data, stateRoot, result.RuntimeDir)
	if err != nil {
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
	path := runtimeBlocker(root, link.GatewayRuntimeDir, link.StateDir)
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
	path, err := savedEgressLink(r)
	if err != nil {
		return err
	}
	output, err := exec.Command(connector, "egress", "link", "check", "--config", path).CombinedOutput()
	if err != nil {
		return fmt.Errorf("local Egress ownership: %w: %s", err, output)
	}
	return nil
}
func egressReady(r *record) error {
	if r.Egress == nil {
		return nil
	}
	var status struct {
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
		path, err := savedEgressLink(r)
		if err != nil {
			return err
		}
		output, err := exec.Command(connector, "egress", "link", "check", "--config", path).Output()
		if err != nil {
			return err
		}
		var link struct {
			PairValid        bool `json:"pair_valid"`
			SwitchRunning    bool `json:"switch_running"`
			RecoveryRequired bool `json:"recovery_required"`
		}
		if err = json.Unmarshal(output, &link); err != nil {
			return err
		}
		if !link.PairValid || !link.SwitchRunning || link.RecoveryRequired {
			return errors.New("local Egress wiring requires recovery")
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
