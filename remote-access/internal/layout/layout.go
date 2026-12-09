// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Package layout is the address and port plan inside a TT-Studio tunnel, shared by the box and the desktop client.
//
// The tunnel subnet is 10.79.0.0/24. The box is the origin A = 10.79.0.1. WireGuard pins every peer to its /32, so a
// connection's source address says what kind of peer opened it:
//
//   - devices, 10.79.0.2–.199: the TT-Studio UI (3000), the LiteLLM gateway (4000), marketplace apps (3080–3099)
//     and the tunnel API (9444);
//   - bootstrap peers, 10.79.0.200–.254 (one per open pairing link): the tunnel API (9444) only.
//
// The box terminates the tunnel in a userspace network stack, so these ports are the only things that exist on A:
// there is no host network behind the tunnel to reach.
package layout

import "net/netip"

// MTU of the tunnel on both ends.
const MTU = 1280

// Tunnel addressing.
var (
	Subnet = netip.MustParsePrefix("10.79.0.0/24")
	Origin = netip.MustParseAddr("10.79.0.1")
)

// Peer address ranges (last octet).
const (
	DeviceFirst    = 2
	DeviceLast     = 199
	BootstrapFirst = 200
	BootstrapLast  = 254
)

// Ports on A.
const (
	UIPort        = 3000
	GatewayPort   = 4000
	AppsFirstPort = 3080
	AppsLastPort  = 3099
	PairingPort   = 9444
)

// IsDevice reports whether a tunnel address belongs to the paired-device range.
func IsDevice(address netip.Addr) bool {
	if !address.Is4() || !Subnet.Contains(address) {
		return false
	}
	last := address.As4()[3]
	return last >= DeviceFirst && last <= DeviceLast
}

// IsBootstrap reports whether a tunnel address belongs to the pending-pairing range.
func IsBootstrap(address netip.Addr) bool {
	if !address.Is4() || !Subnet.Contains(address) {
		return false
	}
	last := address.As4()[3]
	return last >= BootstrapFirst && last <= BootstrapLast
}

// DevicePortAllowed reports whether a paired device may open a TCP connection to this port on A.
func DevicePortAllowed(port uint16) bool {
	return port == UIPort || port == GatewayPort || port == PairingPort ||
		(port >= AppsFirstPort && port <= AppsLastPort)
}

// RelayPorts are the ports on A that relay to the same service on the box (everything but the tunnel API).
func RelayPorts() []uint16 {
	ports := []uint16{UIPort, GatewayPort}
	for p := AppsFirstPort; p <= AppsLastPort; p++ {
		ports = append(ports, uint16(p))
	}
	return ports
}
