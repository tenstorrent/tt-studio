// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Package client is a desktop's in-process tunnel to a TT-Studio box: one WireGuard device over a userspace
// netstack (no TUN, no VPN driver, no admin rights), carrying only TCP streams to the box's origin address A. It is
// what the tt-studio-tunnel sidecar uses.
package client

import (
	"context"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"strconv"
	"strings"
	"sync"
	"time"

	"golang.zx2c4.com/wireguard/conn"
	"golang.zx2c4.com/wireguard/device"
	"golang.zx2c4.com/wireguard/tun/netstack"

	"github.com/tenstorrent/tt-studio/remote-access/internal/layout"
	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

var (
	ErrStopped  = errors.New("tunnel is not running")
	ErrNotDev   = errors.New("only the box's origin address can be dialed")
	ErrEndpoint = errors.New("endpoint")
)

// Spec is one tunnel bring-up: this device's key and address, the box's key, and one endpoint to use.
type Spec struct {
	PrivateKey      pairing.Key
	ServerPublicKey pairing.Key
	Address         netip.Addr
	Origin          netip.Addr
	Endpoint        string // host:port; a name is resolved at Start
	MTU             int
}

// SpecFor makes a Spec from a saved device config and one of its endpoints.
func SpecFor(c pairing.DeviceConfig, endpoint string) Spec {
	return Spec{PrivateKey: c.PrivateKey, ServerPublicKey: c.ServerPublicKey, Address: c.Address,
		Origin: c.Origin, Endpoint: endpoint, MTU: c.MTU}
}

// ResolveEndpoint turns "host:port" into an IPv4 address and port (WireGuard needs an address).
func ResolveEndpoint(ctx context.Context, endpoint string) (netip.AddrPort, error) {
	host, portText, err := net.SplitHostPort(endpoint)
	if err != nil {
		return netip.AddrPort{}, fmt.Errorf("%w: %q is not host:port", ErrEndpoint, endpoint)
	}
	port, err := strconv.ParseUint(portText, 10, 16)
	if err != nil || port == 0 {
		return netip.AddrPort{}, fmt.Errorf("%w: bad port in %q", ErrEndpoint, endpoint)
	}
	if a, err := netip.ParseAddr(host); err == nil {
		return netip.AddrPortFrom(a.Unmap(), uint16(port)), nil
	}
	ips, err := net.DefaultResolver.LookupNetIP(ctx, "ip4", host)
	if err != nil || len(ips) == 0 {
		return netip.AddrPort{}, fmt.Errorf("%w: can't resolve %q", ErrEndpoint, host)
	}
	return netip.AddrPortFrom(ips[0].Unmap(), uint16(port)), nil
}

// Tunnel is one device tunnel. Its zero value is stopped; every method is safe for concurrent use.
type Tunnel struct {
	mu   sync.Mutex
	dev  *device.Device
	tnet *netstack.Net
	spec Spec
	addr netip.AddrPort
}

// Start brings the device up for spec (stopping any previous one).
func (t *Tunnel) Start(ctx context.Context, spec Spec) error {
	if spec.MTU == 0 {
		spec.MTU = layout.MTU
	}
	endpoint, err := ResolveEndpoint(ctx, spec.Endpoint)
	if err != nil {
		return err
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	t.stopLocked()
	tun, tnet, err := netstack.CreateNetTUN([]netip.Addr{spec.Address}, nil, spec.MTU)
	if err != nil {
		return err
	}
	dev := device.NewDevice(tun, conn.NewDefaultBind(), device.NewLogger(device.LogLevelSilent, ""))
	setting := fmt.Sprintf(
		"private_key=%s\nlisten_port=0\nreplace_peers=true\npublic_key=%s\nendpoint=%s\n"+
			"replace_allowed_ips=true\nallowed_ip=%s/32\npersistent_keepalive_interval=25\n",
		hex.EncodeToString(spec.PrivateKey[:]), hex.EncodeToString(spec.ServerPublicKey[:]), endpoint, spec.Origin,
	)
	if err := dev.IpcSet(setting); err != nil {
		dev.Close()
		return fmt.Errorf("configure tunnel: %w", err)
	}
	if err := dev.Up(); err != nil {
		dev.Close()
		return err
	}
	t.dev, t.tnet, t.spec, t.addr = dev, tnet, spec, endpoint
	return nil
}

// Stop closes the device; open streams fail. Idempotent.
func (t *Tunnel) Stop() {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.stopLocked()
}

func (t *Tunnel) stopLocked() {
	if t.dev != nil {
		t.dev.Close()
	}
	t.dev, t.tnet = nil, nil
}

// Endpoint is the resolved endpoint in use.
func (t *Tunnel) Endpoint() netip.AddrPort {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.addr
}

// Dial opens one TCP stream to A:port inside the tunnel.
func (t *Tunnel) Dial(ctx context.Context, port uint16) (net.Conn, error) {
	t.mu.Lock()
	tnet, origin := t.tnet, t.spec.Origin
	t.mu.Unlock()
	if tnet == nil {
		return nil, ErrStopped
	}
	return tnet.DialContextTCPAddrPort(ctx, netip.AddrPortFrom(origin, port))
}

// DialContext lets net/http use the tunnel: only addresses on A are dialed, whatever the URL says.
func (t *Tunnel) DialContext(ctx context.Context, _, address string) (net.Conn, error) {
	ap, err := netip.ParseAddrPort(address)
	if err != nil {
		return nil, ErrNotDev
	}
	t.mu.Lock()
	origin := t.spec.Origin
	t.mu.Unlock()
	if ap.Addr() != origin {
		return nil, ErrNotDev
	}
	return t.Dial(ctx, ap.Port())
}

// HTTPClient makes requests to http://A:port/... through the tunnel.
func (t *Tunnel) HTTPClient(timeout time.Duration) *http.Client {
	return &http.Client{Timeout: timeout, Transport: &http.Transport{DialContext: t.DialContext, DisableKeepAlives: true}}
}

// Rebind opens a new UDP socket (a new source port), after a network change.
func (t *Tunnel) Rebind() error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.dev == nil {
		return ErrStopped
	}
	return t.dev.IpcSet("listen_port=0\n")
}

// Status reads the device's counters.
type Status struct {
	Running       bool      `json:"running"`
	Endpoint      string    `json:"endpoint,omitempty"`
	LastHandshake time.Time `json:"last_handshake"`
	RxBytes       uint64    `json:"rx_bytes"`
	TxBytes       uint64    `json:"tx_bytes"`
}

func (t *Tunnel) Status() Status {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.dev == nil {
		return Status{}
	}
	s := Status{Running: true, Endpoint: t.addr.String()}
	text, err := t.dev.IpcGet()
	if err != nil {
		return s
	}
	values := map[string]string{}
	for _, line := range strings.Split(text, "\n") {
		if k, v, ok := strings.Cut(line, "="); ok {
			values[k] = v
		}
	}
	sec, _ := strconv.ParseInt(values["last_handshake_time_sec"], 10, 64)
	nsec, _ := strconv.ParseInt(values["last_handshake_time_nsec"], 10, 64)
	if sec != 0 || nsec != 0 {
		s.LastHandshake = time.Unix(sec, nsec)
	}
	s.RxBytes, _ = strconv.ParseUint(values["rx_bytes"], 10, 64)
	s.TxBytes, _ = strconv.ParseUint(values["tx_bytes"], 10, 64)
	return s
}

// OriginURL is http://A:port + path.
func OriginURL(origin netip.Addr, port uint16, path string) string {
	return "http://" + netip.AddrPortFrom(origin, port).String() + path
}

// ConnectAny brings the tunnel up on the first endpoint that answers the box's tunnel API within probe (LAN
// endpoints come first, so a device at home doesn't depend on the router's port forward or hairpin NAT). check is
// called on the tunnel's HTTP client and decides whether the endpoint works.
func (t *Tunnel) ConnectAny(ctx context.Context, base Spec, endpoints []string, probe time.Duration,
	check func(*http.Client) error) (string, error) {
	var errs []string
	for _, ep := range endpoints {
		spec := base
		spec.Endpoint = ep
		if err := t.Start(ctx, spec); err != nil {
			errs = append(errs, ep+": "+err.Error())
			continue
		}
		if err := check(t.HTTPClient(probe)); err == nil {
			return ep, nil
		} else {
			errs = append(errs, ep+": "+err.Error())
		}
		t.Stop()
	}
	return "", fmt.Errorf("couldn't reach the box on any endpoint (%s)", strings.Join(errs, "; "))
}
