// SPDX-License-Identifier: Apache-2.0
package main

import (
	"errors"
	"fmt"
	"net"
	"slices"
	"sort"
	"strings"

	"github.com/kuasar-sandbox/connector/pkg/vswitch"
	"github.com/vishvananda/netlink"
	"golang.org/x/sys/unix"
)

// Shared devices stay in the primary namespace throughout the generation.
// Never put their names in the legacy transit handoff/restore record.
type sharedTransit struct {
	Name      string   `json:"name"`
	Index     int      `json:"ifindex,omitempty"`
	MAC       string   `json:"mac,omitempty"`
	Addresses []string `json:"addresses,omitempty"`
}

func (r *record) validateTransitRecord() error {
	if sharedEgress(r) {
		if r.Schema != 3 {
			return errors.New("shared Egress requires recovery schema 3")
		}
		for _, name := range r.Egress.SharedInterfaces {
			if err := safeName(name); err != nil {
				return err
			}
		}
	}
	if r.Shared == nil {
		if r.Schema == 3 && !sharedEgress(r) {
			return errors.New("missing shared transit identity")
		}
		return nil
	}
	if r.Schema != 3 || r.Transit != (transit{}) || localEgress(r) {
		return errors.New("shared transit cannot use a legacy device handoff")
	}
	if err := safeName(r.Shared.Name); err != nil {
		return err
	}
	if r.Shared.Index <= 0 || r.Shared.MAC == "" || len(r.Shared.Addresses) == 0 {
		return errors.New("incomplete shared transit record")
	}
	return nil
}

func inspectShared(name string, fixed *net.IPNet) (*sharedTransit, error) {
	handle, err := netlink.NewHandle(unix.NETLINK_ROUTE)
	if err != nil {
		return nil, err
	}
	defer handle.Close()
	return inspectSharedAt(handle, name, fixed)
}

func inspectSharedAt(handle *netlink.Handle, name string, fixed *net.IPNet) (*sharedTransit, error) {
	l, err := handle.LinkByName(name)
	if err != nil {
		return nil, err
	}
	a := l.Attrs()
	if a.Flags&net.FlagUp == 0 || a.Flags&net.FlagLoopback != 0 || len(a.HardwareAddr) != 6 {
		return nil, fmt.Errorf("shared transit %s must be an UP Ethernet device", name)
	}
	ips, err := handle.AddrList(l, netlink.FAMILY_V4)
	if err != nil {
		return nil, err
	}
	s := &sharedTransit{Name: name, Index: a.Index, MAC: a.HardwareAddr.String()}
	s.Addresses = selectedAddresses(ips, fixed)
	if len(s.Addresses) == 0 {
		return nil, fmt.Errorf("shared transit %s has no matching IPv4 address", name)
	}
	return s, nil
}

func selectedAddresses(ips []netlink.Addr, fixed *net.IPNet) []string {
	var selected []string
	for _, ip := range ips {
		if !ip.IP.IsGlobalUnicast() || ip.Flags&(unix.IFA_F_TENTATIVE|unix.IFA_F_DADFAILED) != 0 {
			continue
		}
		if fixed == nil || fixed.String() == ip.IPNet.String() {
			selected = append(selected, ip.IPNet.String())
		}
	}
	sort.Strings(selected)
	return selected
}

func (s *sharedTransit) verify() error {
	if s == nil {
		return nil
	}
	current, err := inspectShared(s.Name, nil)
	if err != nil {
		return err
	}
	if current.Index != s.Index || current.MAC != s.MAC {
		return fmt.Errorf("shared transit %s changed identity", s.Name)
	}
	for _, a := range s.Addresses {
		if !slices.Contains(current.Addresses, a) {
			return fmt.Errorf("shared transit %s lost %s", s.Name, a)
		}
	}
	return nil
}

func sameTransit(a, b *record) bool {
	if a.Transit.Name != b.Transit.Name {
		return false
	}
	if a.Shared == nil || b.Shared == nil {
		return a.Shared == b.Shared
	}
	return a.Shared.Name == b.Shared.Name
}

// Repeat the original selection immediately before the network unit
// starts the switch. Only auto mode includes newly added addresses.
func verifySelection(s *sharedTransit, paths []string) error {
	cfg, err := vswitch.LoadConfigFile(strings.Join(paths, ":"))
	if err != nil {
		return err
	}
	current, err := inspectShared(s.Name, cfg.TransitAddr)
	if err != nil {
		return err
	}
	if s.Index != current.Index || s.MAC != current.MAC || !slices.Equal(s.Addresses, current.Addresses) {
		return fmt.Errorf("shared transit %s identity or selected addresses changed before activation, repeat preparation", s.Name)
	}
	return nil
}

func sharedReady(r *record) error { return checkActiveTransit(r, true) }

func checkActiveTransit(r *record, requireReady bool) error {
	if r.Shared == nil {
		return nil
	}
	if err := r.Shared.verify(); err != nil {
		return err
	}
	s, err := vswitch.Status(r.SwitchName)
	if err != nil {
		return err
	}
	return checkTransitLeases(r, s, requireReady)
}

func checkTransitLeases(r *record, s *vswitch.StatusOutput, requireReady bool) error {
	if !slices.Equal(s.TransitDevAddresses, r.Shared.Addresses) {
		return fmt.Errorf("shared transit leases differ from preparation on %s: got %v expected %v", r.Shared.Name, s.TransitDevAddresses, r.Shared.Addresses)
	}
	if s.TransitDevMode != "shared" || s.TransitDev != r.Shared.Name || (requireReady && !s.IsReady()) {
		return fmt.Errorf("shared switch %s is not ready on %s: %s", r.SwitchName, r.Shared.Name, s.GetNotReadyReasons())
	}
	return nil
}
