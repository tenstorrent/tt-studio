// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package client

import (
	"context"
	"encoding/hex"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"regexp"
	"testing"
	"time"

	"golang.zx2c4.com/wireguard/conn"
	"golang.zx2c4.com/wireguard/device"
	"golang.zx2c4.com/wireguard/tun/netstack"

	"github.com/tenstorrent/tt-studio/remote-access/internal/layout"
	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

// fakeBox is a WireGuard server on loopback whose "host" is a netstack holding A, with HTTP on A:9444 and A:3000.
// What a peer may reach on a real box is the box's business (cmd/tt-studio-remote tests it end to end).
type fakeBox struct {
	public   pairing.Key
	endpoint string
	dev      *device.Device
}

func newFakeBox(t *testing.T, peer pairing.Key, peerAddr netip.Addr) *fakeBox {
	t.Helper()
	private, public, _ := pairing.Keypair()
	stack, tnet, err := netstack.CreateNetTUN([]netip.Addr{layout.Origin}, nil, layout.MTU)
	if err != nil {
		t.Fatal(err)
	}
	silent := &device.Logger{Verbosef: device.DiscardLogf, Errorf: device.DiscardLogf}
	dev := device.NewDevice(stack, conn.NewStdNetBind(), silent)
	if err := dev.IpcSet(fmt.Sprintf("private_key=%s\nlisten_port=0\npublic_key=%s\nallowed_ip=%s/32\n",
		hex.EncodeToString(private[:]), hex.EncodeToString(peer[:]), peerAddr)); err != nil {
		t.Fatal(err)
	}
	if err := dev.Up(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(dev.Close)
	cfg, _ := dev.IpcGet()
	port := regexp.MustCompile(`listen_port=(\d+)`).FindStringSubmatch(cfg)[1]
	box := &fakeBox{public: public, endpoint: "127.0.0.1:" + port, dev: dev}
	serve := func(p uint16, h http.Handler) {
		ln, err := tnet.ListenTCPAddrPort(netip.AddrPortFrom(layout.Origin, p))
		if err != nil {
			t.Fatal(err)
		}
		go http.Serve(ln, h)
	}
	serve(layout.PairingPort, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintf(w, `{"ok":true,"from":%q}`, r.RemoteAddr)
	}))
	serve(layout.UIPort, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, "tt-studio ui") }))
	return box
}

func TestTunnelConnectsAndDialsOnlyA(t *testing.T) {
	private, public, _ := pairing.Keypair()
	address := netip.MustParseAddr("10.79.0.2")
	box := newFakeBox(t, public, address)
	var tun Tunnel
	defer tun.Stop()
	base := Spec{PrivateKey: private, ServerPublicKey: box.public, Address: address, Origin: layout.Origin, MTU: layout.MTU}
	ctx := context.Background()

	// A dead endpoint first, as when the LAN endpoint isn't reachable away from home.
	used, err := tun.ConnectAny(ctx, base, []string{"127.0.0.1:9", box.endpoint}, 3*time.Second, func(c *http.Client) error {
		resp, err := c.Get(OriginURL(layout.Origin, layout.PairingPort, "/v1/ping"))
		if err != nil {
			return err
		}
		defer resp.Body.Close()
		body, _ := io.ReadAll(resp.Body)
		if !regexp.MustCompile(`10\.79\.0\.2:`).Match(body) {
			return fmt.Errorf("box saw %s", body)
		}
		return nil
	})
	if err != nil || used != box.endpoint {
		t.Fatalf("ConnectAny = %q, %v", used, err)
	}

	// The UI port works through a plain stream.
	resp, err := tun.HTTPClient(3 * time.Second).Get(OriginURL(layout.Origin, layout.UIPort, "/"))
	if err != nil {
		t.Fatal(err)
	}
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if string(body) != "tt-studio ui" {
		t.Fatalf("UI body %q", body)
	}

	// Nothing but A can be dialed, whatever the URL says.
	if _, err := tun.DialContext(ctx, "tcp", "192.168.50.11:3000"); err != ErrNotDev {
		t.Fatalf("dial outside A: %v", err)
	}
	if st := tun.Status(); !st.Running || st.LastHandshake.IsZero() || st.Endpoint != box.endpoint {
		t.Fatalf("status %+v", st)
	}
	if err := tun.Rebind(); err != nil {
		t.Fatal(err)
	}
	// Still works after a rebind (new source port).
	if _, err := tun.HTTPClient(3 * time.Second).Get(OriginURL(layout.Origin, layout.UIPort, "/")); err != nil {
		t.Fatalf("after rebind: %v", err)
	}
}

func TestResolveEndpoint(t *testing.T) {
	ctx := context.Background()
	if ap, err := ResolveEndpoint(ctx, "192.168.50.11:27343"); err != nil || ap.String() != "192.168.50.11:27343" {
		t.Fatalf("%v %v", ap, err)
	}
	if ap, err := ResolveEndpoint(ctx, "localhost:27343"); err != nil || !ap.Addr().IsLoopback() {
		t.Fatalf("name: %v %v", ap, err)
	}
	for _, bad := range []string{"192.168.50.11", "host:0", "host:99999", ":1"} {
		if _, err := ResolveEndpoint(ctx, bad); err == nil {
			t.Errorf("%q accepted", bad)
		}
	}
	_ = net.IPv4len
}
