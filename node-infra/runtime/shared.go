// SPDX-License-Identifier: Apache-2.0
package main

import (
	"errors"
	"fmt"
	"net"
	"slices"
	"sort"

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
	if r.Shared == nil {
		if r.Schema == 3 {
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
	l, err := netlink.LinkByName(name)
	if err != nil {
		return nil, err
	}
	a := l.Attrs()
	if a.Flags&net.FlagUp == 0 || a.Flags&net.FlagLoopback != 0 || len(a.HardwareAddr) != 6 {
		return nil, fmt.Errorf("shared transit %s must be an UP Ethernet device", name)
	}
	ips, err := netlink.AddrList(l, netlink.FAMILY_V4)
	if err != nil {
		return nil, err
	}
	s := &sharedTransit{Name: name, Index: a.Index, MAC: a.HardwareAddr.String()}
	for _, ip := range ips {
		if !ip.IP.IsGlobalUnicast() || ip.Flags&(unix.IFA_F_TENTATIVE|unix.IFA_F_DADFAILED) != 0 {
			continue
		}
		if fixed == nil || fixed.String() == ip.IPNet.String() {
			s.Addresses = append(s.Addresses, ip.IPNet.String())
		}
	}
	if len(s.Addresses) == 0 {
		return nil, fmt.Errorf("shared transit %s has no matching IPv4 address", name)
	}
	sort.Strings(s.Addresses)
	return s, nil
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

func sharedReady(r *record) error {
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
	if s.TransitDevMode != "shared" || s.TransitDev != r.Shared.Name || !s.IsReady() {
		return fmt.Errorf("shared switch %s is not ready on %s: %s", r.SwitchName, r.Shared.Name, s.GetNotReadyReasons())
	}
	return nil
}
