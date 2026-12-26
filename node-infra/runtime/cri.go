// SPDX-License-Identifier: Apache-2.0
package main

import (
	"fmt"
	"os"
	"path/filepath"
	"syscall"
)

const criOwner = "/run/node-infra/cri-owner"

// Only an explicitly provisioned Pod-scoped local pair has no external
// recovery requirement. A borrowed device, even on an unrelated external
// namespace, still needs the host's retained handles.
func podLocalPair(r *record) bool {
	if r.Shared != nil || !sharedEgress(r) || !localEgress(r) || r.Egress.Link.GatewayNS != "egress" {
		return false
	}
	current, err := inode("/proc/self/ns/net")
	if err != nil {
		return false
	}
	primary, err := inode("/proc/1/ns/net")
	if err != nil || primary == current {
		return false
	}
	_, owner, err := namespaceIdentity(criOwner)
	if err != nil || owner != current {
		return false
	}
	_, gateway, err := namespaceIdentity(filepath.Join(inputsRoot, r.Egress.Link.GatewayNS))
	return err == nil && gateway == primary
}

// CRI exec probes and ExecReload start in the Pod namespace, but the
// Connector local-link API resolves OwnerNS="" in the caller's namespace.
func enterPodOwner(args []string) error {
	_, owner, err := namespaceIdentity(criOwner)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	current, err := inode("/proc/self/ns/net")
	if err != nil || current == owner {
		return err
	}
	program, err := os.Executable()
	if err != nil {
		return err
	}
	const nsenter = "/usr/bin/nsenter"
	argv := append([]string{nsenter, "--net=" + criOwner, program}, args...)
	return fmt.Errorf("enter Pod owner: %w", syscall.Exec(nsenter, argv, os.Environ()))
}
