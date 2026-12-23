// SPDX-License-Identifier: Apache-2.0
package main

import (
	"encoding/binary"
	"errors"
	"fmt"
	"net"
	"os/exec"
	"path/filepath"
	"strings"

	"github.com/kuasar-sandbox/connector/pkg/vswitch"
	"github.com/vishvananda/netlink"
	"github.com/vishvananda/netns"
	"golang.org/x/sys/unix"
	"gopkg.in/yaml.v3"
)

// Match Connector's return-route span, including unaligned bases. Decode the
// selected native configuration instead of interpreting YAML independently.
func returnNetworks(cfg *vswitch.Config) []*net.IPNet {
	base := binary.BigEndian.Uint32(cfg.FloatingIPBase.To4())
	span := uint64(1) << (12 + cfg.GenerationBits)
	mask := net.CIDRMask(20-int(cfg.GenerationBits), 32)
	end := make(net.IP, 4)
	binary.BigEndian.PutUint32(end, uint32(uint64(base)+span-1))
	first := &net.IPNet{IP: cfg.FloatingIPBase.Mask(mask), Mask: mask}
	result := []*net.IPNet{first}
	if !first.Contains(end) {
		result = append(result, &net.IPNet{IP: end.Mask(mask), Mask: mask})
	}
	return result
}

func overlaps(a, b *net.IPNet) bool { return a.Contains(b.IP) || b.Contains(a.IP) }

// Inspect borrowed devices in the provider namespace before creating
// any local wiring. PrepareShared independently checks and saves ownership.
// Worker and an independent Gateway claim fragments by namespace, ifindex
// and IPv4 address. Non-initial fragments carry no transport ports.
func checkFragmentOwner(worker, gateway *sharedTransit) error {
	if len(gateway.Addresses) != 1 {
		return fmt.Errorf("shared Egress %s requires one usable IPv4 prefix", gateway.Name)
	}
	if worker == nil || worker.Index != gateway.Index {
		return nil
	}
	addr, _, err := net.ParseCIDR(gateway.Addresses[0])
	if err != nil {
		return err
	}
	for _, prefix := range worker.Addresses {
		ip, _, err := net.ParseCIDR(prefix)
		if err != nil {
			return err
		}
		if ip.Equal(addr) {
			return fmt.Errorf("Worker %s and Gateway %s conflict on fragment reassembly for %s", worker.Name, gateway.Name, ip)
		}
	}
	return nil
}

func preflightGateway(r *record) error {
	var input *namespace
	if localEgress(r) {
		// The CLI fills MainNetNSInode after preflight. Compare the live
		// handle here, including pairs with dedicated external exits.
		for i := range r.Namespaces {
			ns := &r.Namespaces[i]
			if ns.Name != r.Egress.Link.GatewayNS || !ns.External {
				continue
			}
			var current unix.Stat_t
			if err := unix.Stat("/proc/self/ns/net", &current); err != nil {
				return err
			}
			if current.Dev == ns.InputDevice && current.Ino == ns.InputInode {
				return errors.New("local Egress gateway must use a distinct network namespace from the primary owner")
			}
			input = ns
			break
		}
	}
	if !sharedEgress(r) {
		return nil
	}
	var handle *netlink.Handle
	var err error
	worker := r.Shared
	if localEgress(r) {
		worker = nil // A managed pair receives in a different namespace.
		name := r.Egress.Link.GatewayNS
		if input == nil {
			return fmt.Errorf("shared Egress requires external gateway namespace %q", name)
		}
		ns, err := netns.GetFromPath(filepath.Join(inputsRoot, name))
		if err != nil {
			return err
		}
		defer ns.Close()
		var st unix.Stat_t
		if err := unix.Fstat(int(ns), &st); err != nil {
			return err
		}
		if st.Dev != input.InputDevice || st.Ino != input.InputInode {
			return fmt.Errorf("gateway namespace input %s changed", name)
		}
		handle, err = netlink.NewHandleAt(ns, unix.NETLINK_ROUTE)
		if err != nil {
			return err
		}
	} else {
		handle, err = netlink.NewHandle(unix.NETLINK_ROUTE)
		if err != nil {
			return err
		}
	}
	defer handle.Close()
	for _, name := range r.Egress.SharedInterfaces {
		link, err := inspectSharedAt(handle, name, nil)
		if err != nil {
			return fmt.Errorf("shared Egress %s: %w", name, err)
		}
		if err := checkFragmentOwner(worker, link); err != nil {
			return err
		}
	}
	return nil
}

func preflight(r *record) error {
	cfg := r.config
	if cfg == nil {
		return errors.New("missing parsed preflight configuration")
	}
	var err error
	if r.Shared != nil {
		r.Shared, err = inspectShared(r.Shared.Name, cfg.TransitAddr)
		if err != nil {
			return err
		}
	}
	if err := externalInputs(r); err != nil {
		return err
	}
	if err := preflightGateway(r); err != nil {
		return err
	}
	for _, m := range r.Management {
		var handle *netlink.Handle
		if m.Namespace == "" {
			handle, err = netlink.NewHandle()
		} else {
			external := false
			for _, ns := range r.Namespaces {
				if ns.Name == m.Namespace {
					external = ns.External
				}
			}
			if !external {
				continue
			}
			ns, nsErr := netns.GetFromPath(filepath.Join(inputsRoot, m.Namespace))
			if nsErr != nil {
				return nsErr
			}
			handle, err = netlink.NewHandleAt(ns)
			ns.Close()
		}
		if err != nil {
			return err
		}
		err = preflightPlane(handle, m, returnNetworks(cfg))
		handle.Close()
		if err != nil {
			return fmt.Errorf("management namespace %q: %w", m.Namespace, err)
		}
	}
	return checkListeners()
}

func preflightPlane(handle *netlink.Handle, m management, wanted []*net.IPNet) error {
	links, err := handle.LinkList()
	if err != nil {
		return err
	}
	for _, link := range links {
		if link.Attrs().Name == m.Device {
			return fmt.Errorf("management interface %s already exists", m.Device)
		}
	}
	for _, address := range m.Addresses {
		_, subnet, err := net.ParseCIDR(address)
		if err != nil {
			return err
		}
		wanted = append(wanted, subnet)
	}
	routes, err := handle.RouteListFiltered(netlink.FAMILY_V4, &netlink.Route{}, netlink.RT_FILTER_TABLE)
	if err != nil {
		return err
	}
	for _, route := range routes {
		if route.Dst == nil {
			continue
		}
		if prefix, _ := route.Dst.Mask.Size(); prefix == 0 {
			continue
		}
		for _, subnet := range wanted {
			if overlaps(route.Dst, subnet) {
				return fmt.Errorf("management network %s conflicts with existing route %s (table %d)", subnet, route.Dst, route.Table)
			}
		}
	}
	addresses, err := handle.AddrList(nil, netlink.FAMILY_V4)
	if err != nil {
		return err
	}
	for _, address := range addresses {
		for _, subnet := range wanted {
			if overlaps(address.IPNet, subnet) {
				return fmt.Errorf("management network %s conflicts with existing address %s", subnet, address.IPNet)
			}
		}
	}
	return nil
}

// Probe ordinary native TCP listeners, using the native CLI's normalized output.
// SDK Configure hooks and inherited fd expressions remain native startup checks.
func checkListeners() error {
	outputs := map[string][]byte{}
	for _, role := range []string{"conductor", "proxy"} {
		output, err := exec.Command("/usr/libexec/node-infra/service", "config", role).Output()
		if err != nil {
			return fmt.Errorf("native %s configuration: %w", role, err)
		}
		outputs[role] = output
	}
	addresses, err := listenerAddresses(outputs["conductor"], outputs["proxy"])
	if err != nil {
		return err
	}
	return probeListeners(addresses)
}

func listenerAddresses(conductorConfig, proxyConfig []byte) ([]string, error) {
	var conductor struct {
		Paths struct {
			Executable string `yaml:"conductor_executable"`
		} `yaml:"paths"`
		API struct {
			Listen string `yaml:"listen"`
		} `yaml:"api"`
		MMDS struct {
			Enabled bool   `yaml:"enabled"`
			Listen  string `yaml:"listen"`
		} `yaml:"mmds"`
		Proxy struct {
			MetricsListen string `yaml:"metrics_listen"`
		} `yaml:"proxy"`
	}
	var proxy struct {
		Paths struct {
			Executable string `yaml:"proxy_executable"`
		} `yaml:"paths"`
		DataListen    string `yaml:"data_listen"`
		MetricsListen string `yaml:"metrics_listen"`
		ProxyNetNS    string `yaml:"proxy_netns"`
	}
	if err := yaml.Unmarshal(conductorConfig, &conductor); err != nil {
		return nil, err
	}
	if err := yaml.Unmarshal(proxyConfig, &proxy); err != nil {
		return nil, err
	}
	// A custom SDK Configure hook can replace these addresses. As in the
	// native config CLI, defer that service's final validation to startup.
	var addresses []string
	if conductor.Paths.Executable == "" {
		addresses = append(addresses, conductor.API.Listen, conductor.Proxy.MetricsListen)
	}
	if proxy.Paths.Executable == "" {
		addresses = append(addresses, proxy.DataListen, proxy.MetricsListen)
	}
	if conductor.Paths.Executable == "" && proxy.Paths.Executable == "" &&
		conductor.MMDS.Enabled && proxy.ProxyNetNS == "" {
		addresses = append(addresses, conductor.MMDS.Listen)
	}
	return addresses, nil
}

func probeListeners(addresses []string) error {
	var listeners []net.Listener
	defer func() {
		for _, listener := range listeners {
			listener.Close()
		}
	}()
	for _, address := range addresses {
		if address == "" || strings.HasPrefix(address, "fd=") {
			continue
		}
		listener, err := net.Listen("tcp", address)
		if err != nil {
			return fmt.Errorf("native listener %s unavailable in primary namespace: %w", address, err)
		}
		listeners = append(listeners, listener)
	}
	return nil
}

// Before assigning VIPs or route_localnet, prove the named device is the peer
// of this generation's switch veth. Cleanup removes that private switch end;
// it never deletes a primary interface by a configured name.
func verifyManagementPeer(r *record, m management) error {
	if m.SwitchDevice == "" {
		return nil
	} // schema-1 records from older images
	switchNS, err := netns.GetFromName(r.SwitchNetNS)
	if err != nil {
		return err
	}
	defer switchNS.Close()
	managementNS, err := netns.Get()
	if m.Namespace != "" {
		if err == nil {
			managementNS.Close()
		}
		managementNS, err = netns.GetFromName(m.Namespace)
	}
	if err != nil {
		return err
	}
	defer managementNS.Close()
	sw, err := netlink.NewHandleAt(switchNS)
	if err != nil {
		return err
	}
	defer sw.Close()
	mgmt, err := netlink.NewHandleAt(managementNS)
	if err != nil {
		return err
	}
	defer mgmt.Close()
	peer, err := sw.LinkByName(m.SwitchDevice)
	if err != nil {
		return err
	}
	link, err := mgmt.LinkByName(m.Device)
	if err != nil {
		return err
	}
	// Connector also allows both veth ends in the same private namespace.
	// That topology has no cross-namespace ID, but still has reciprocal indexes.
	if !switchNS.Equal(managementNS) {
		nsid, err := mgmt.GetNetNsIdByFd(int(switchNS))
		if err != nil {
			return err
		}
		if nsid < 0 || link.Attrs().NetNsID != nsid {
			return errors.New("management peer belongs to another network namespace")
		}
	}
	if peer.Type() != "veth" || link.Type() != "veth" ||
		peer.Attrs().ParentIndex != link.Attrs().Index || link.Attrs().ParentIndex != peer.Attrs().Index {
		return errors.New("management interface is not the retained switch's peer; refusing address changes")
	}
	return nil
}
