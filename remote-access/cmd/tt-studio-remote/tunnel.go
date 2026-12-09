// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package main

import (
	"encoding/hex"
	"errors"
	"fmt"
	"log"
	"net"
	"net/http"
	"net/netip"
	"sort"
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

// Tunnel is the box's end of every device tunnel while remote access is on: one WireGuard device whose "network" is a
// userspace TCP/IP stack holding only A. The only things a peer can reach are the listeners opened on that stack
// below (the tunnel API and the relays), each of which also checks what kind of peer is calling. No TUN device, no
// capabilities, nothing routed to the host.
type Tunnel struct {
	dev       *device.Device
	tnet      *netstack.Net
	port      int
	listeners []net.Listener
	servers   []*http.Server

	mu    sync.Mutex
	peers map[pairing.Key]netip.Addr // what the device has now
}

var errPortInUse = errors.New("the WireGuard UDP port is in use by another program on this box")

// StartTunnel brings the device up on UDP port and opens the tunnel listeners.
func StartTunnel(g *Gateway, private pairing.Key, port int) (*Tunnel, error) {
	stack, tnet, err := netstack.CreateNetTUN([]netip.Addr{layout.Origin}, nil, layout.MTU)
	if err != nil {
		return nil, err
	}
	silent := &device.Logger{Verbosef: device.DiscardLogf, Errorf: device.DiscardLogf}
	dev := device.NewDevice(stack, conn.NewDefaultBind(), silent)
	if err := dev.IpcSet(fmt.Sprintf("private_key=%s\nlisten_port=%d\n", hex.EncodeToString(private[:]), port)); err != nil {
		dev.Close()
		if strings.Contains(err.Error(), "address already in use") {
			return nil, fmt.Errorf("%w (UDP %d)", errPortInUse, port)
		}
		return nil, err
	}
	if err := dev.Up(); err != nil {
		dev.Close()
		if strings.Contains(err.Error(), "address already in use") {
			return nil, fmt.Errorf("%w (UDP %d)", errPortInUse, port)
		}
		return nil, err
	}
	t := &Tunnel{dev: dev, tnet: tnet, peers: map[pairing.Key]netip.Addr{}}
	t.port = t.listenPort()
	if port != 0 && t.port != port {
		t.Close()
		return nil, fmt.Errorf("%w (UDP %d)", errPortInUse, port)
	}

	listen := func(p uint16) (net.Listener, error) {
		ln, err := tnet.ListenTCPAddrPort(netip.AddrPortFrom(layout.Origin, p))
		if err == nil {
			t.listeners = append(t.listeners, ln)
		}
		return ln, err
	}
	serve := func(p uint16, h http.Handler) error {
		ln, err := listen(p)
		if err != nil {
			return err
		}
		srv := &http.Server{Handler: h, ReadHeaderTimeout: 10 * time.Second}
		t.servers = append(t.servers, srv)
		go func() { _ = srv.Serve(ln) }()
		return nil
	}
	if err := serve(layout.PairingPort, g.TunnelAPI()); err != nil {
		t.Close()
		return nil, err
	}
	if err := serve(layout.UIPort, g.UIProxy()); err != nil {
		t.Close()
		return nil, err
	}
	for _, p := range layout.RelayPorts() {
		if p == layout.UIPort {
			continue
		}
		ln, err := listen(p)
		if err != nil {
			t.Close()
			return nil, err
		}
		go g.TCPRelay(ln, g.relayTarget(p))
	}
	return t, nil
}

// Port is the UDP port WireGuard listens on.
func (t *Tunnel) Port() int { return t.port }

// Close stops the listeners and the device; open streams end.
func (t *Tunnel) Close() {
	for _, srv := range t.servers {
		_ = srv.Close()
	}
	for _, ln := range t.listeners {
		_ = ln.Close()
	}
	t.dev.Close()
}

func (t *Tunnel) ipc() map[string][]string {
	text, err := t.dev.IpcGet()
	if err != nil {
		return nil
	}
	out := map[string][]string{}
	for _, line := range strings.Split(text, "\n") {
		if k, v, ok := strings.Cut(line, "="); ok {
			out[k] = append(out[k], v)
		}
	}
	return out
}

func (t *Tunnel) listenPort() int {
	values := t.ipc()["listen_port"]
	if len(values) == 0 {
		return 0
	}
	n, _ := strconv.Atoi(values[0])
	return n
}

// SetPeers makes the device's peers equal want, touching only peers that change (existing sessions stay up).
func (t *Tunnel) SetPeers(want map[pairing.Key]netip.Addr) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	var b strings.Builder
	removed, added := 0, 0
	for key, addr := range t.peers {
		if w, ok := want[key]; !ok || w != addr {
			fmt.Fprintf(&b, "public_key=%s\nremove=true\n", hex.EncodeToString(key[:]))
			removed++
		}
	}
	keys := make([]pairing.Key, 0, len(want))
	for key := range want {
		keys = append(keys, key)
	}
	sort.Slice(keys, func(i, j int) bool { return want[keys[i]].Less(want[keys[j]]) })
	for _, key := range keys {
		if have, ok := t.peers[key]; ok && have == want[key] {
			continue
		}
		fmt.Fprintf(&b, "public_key=%s\nreplace_allowed_ips=true\nallowed_ip=%s/32\n", hex.EncodeToString(key[:]), want[key])
		added++
	}
	if b.Len() == 0 {
		return nil
	}
	if err := t.dev.IpcSet(b.String()); err != nil {
		return err
	}
	t.peers = make(map[pairing.Key]netip.Addr, len(want))
	for k, v := range want {
		t.peers[k] = v
	}
	log.Printf("tunnel: peers updated (+%d -%d)", added, removed)
	return nil
}

// Handshakes is each peer's last handshake (unix seconds), keyed by its base64 key.
func (t *Tunnel) Handshakes() map[string]uint64 {
	text, err := t.dev.IpcGet()
	out := map[string]uint64{}
	if err != nil {
		return out
	}
	var current string
	for _, line := range strings.Split(text, "\n") {
		k, v, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		switch k {
		case "public_key":
			raw, err := hex.DecodeString(v)
			if err != nil || len(raw) != 32 {
				current = ""
				continue
			}
			var key pairing.Key
			copy(key[:], raw)
			current = key.String()
		case "last_handshake_time_sec":
			if current != "" {
				n, _ := strconv.ParseUint(v, 10, 64)
				out[current] = n
			}
		}
	}
	return out
}
