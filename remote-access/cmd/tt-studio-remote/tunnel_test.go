// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/tenstorrent/tt-studio/remote-access/client"
	"github.com/tenstorrent/tt-studio/remote-access/internal/layout"
	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

// freeUDPPort finds a UDP port nothing is using right now.
func freeUDPPort(t *testing.T) int {
	t.Helper()
	c, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	return c.LocalAddr().(*net.UDPAddr).Port
}

// echoServer is a TCP service on the box's loopback that answers each line with "echo: line".
func echoServer(t *testing.T) int {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				defer c.Close()
				buf := make([]byte, 256)
				n, _ := c.Read(buf)
				fmt.Fprintf(c, "echo: %s", buf[:n])
			}()
		}
	}()
	return ln.Addr().(*net.TCPAddr).Port
}

type box struct {
	t      *testing.T
	g      *Gateway
	api    http.Handler
	uiSeen chan http.Header
	wgPort int
}

// newBox runs a real gateway: WireGuard on a loopback UDP port, the UI and LiteLLM as local test servers.
func newBox(t *testing.T) *box {
	b := &box{t: t, uiSeen: make(chan http.Header, 16)}
	ui := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b.uiSeen <- r.Header.Clone()
		io.WriteString(w, "tt-studio ui at "+r.URL.Path)
	}))
	t.Cleanup(ui.Close)
	uiPort := ui.Listener.Addr().(*net.TCPAddr).Port
	b.wgPort = freeUDPPort(t)
	g, err := NewGateway(Config{StateDir: t.TempDir(), Hostname: "testbox", ListenPort: b.wgPort,
		UIUpstreams:     []string{"127.0.0.1:1", fmt.Sprintf("127.0.0.1:%d", uiPort)}, // the first is dead, like Vite in production
		LiteLLMUpstream: fmt.Sprintf("127.0.0.1:%d", echoServer(t)), LANAddress: "127.0.0.1"})
	if err != nil {
		t.Fatal(err)
	}
	b.g, b.api = g, g.AdminAPI()
	t.Cleanup(func() { g.mu.Lock(); g.stopLocked(); g.mu.Unlock() })
	return b
}

func (b *box) call(method, path string, body any, header ...string) (int, map[string]any) {
	var buf bytes.Buffer
	if body != nil {
		_ = json.NewEncoder(&buf).Encode(body)
	}
	r := httptest.NewRequest(method, path, &buf)
	for i := 0; i+1 < len(header); i += 2 {
		r.Header.Set(header[i], header[i+1])
	}
	w := httptest.NewRecorder()
	b.api.ServeHTTP(w, r)
	var out map[string]any
	_ = json.Unmarshal(w.Body.Bytes(), &out)
	return w.Code, out
}

func get(c *http.Client, port uint16, path string) (int, string, error) {
	resp, err := c.Get(client.OriginURL(layout.Origin, port, path))
	if err != nil {
		return 0, "", err
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(body), nil
}

// pairWithLink does what `tt-studio-tunnel pair --link` does: come in as the bootstrap peer, register a new key.
func pairWithLink(t *testing.T, linkText string) pairing.DeviceConfig {
	t.Helper()
	link, err := pairing.ParseLink(linkText)
	if err != nil {
		t.Fatal(err)
	}
	private, public, _ := pairing.Keypair()
	var tun client.Tunnel
	defer tun.Stop()
	base := client.Spec{PrivateKey: link.BootstrapKey, ServerPublicKey: link.ServerPublicKey, Address: link.BootstrapAddr,
		Origin: layout.Origin, MTU: layout.MTU}
	var prov pairing.Provision
	_, err = tun.ConnectAny(context.Background(), base, link.Endpoints, 3*time.Second, func(c *http.Client) error {
		// A bootstrap peer reaches the tunnel API and nothing else.
		if code, _, err := get(c, layout.UIPort, "/"); err == nil && code != http.StatusForbidden {
			return fmt.Errorf("bootstrap peer got the UI: %d", code)
		}
		body, _ := json.Marshal(map[string]any{"pairing_id": link.PairingID, "secret": link.Secret,
			"public_key": public, "device_name": "test laptop", "os": "Linux"})
		resp, err := c.Post(client.OriginURL(layout.Origin, layout.PairingPort, "/v1/pair/complete"), "application/json", bytes.NewReader(body))
		if err != nil {
			return err
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return fmt.Errorf("complete: %s", resp.Status)
		}
		return json.NewDecoder(resp.Body).Decode(&prov)
	})
	if err != nil {
		t.Fatal(err)
	}
	return prov.Config(private)
}

func connect(t *testing.T, cfg pairing.DeviceConfig) *client.Tunnel {
	t.Helper()
	tun := &client.Tunnel{}
	t.Cleanup(tun.Stop)
	_, err := tun.ConnectAny(context.Background(), client.SpecFor(cfg, ""), cfg.Endpoints, 3*time.Second, func(c *http.Client) error {
		code, _, err := get(c, layout.PairingPort, "/v1/ping")
		if err == nil && code != 200 {
			err = fmt.Errorf("ping %d", code)
		}
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	return tun
}

func TestRemoteAccessEndToEnd(t *testing.T) {
	b := newBox(t)

	// Off: no UDP port, no pairing.
	if code, _ := b.call("POST", "/admin/pairings", nil); code != http.StatusConflict {
		t.Fatalf("pairing while off: %d", code)
	}
	if c, err := net.ListenPacket("udp4", fmt.Sprintf("0.0.0.0:%d", b.wgPort)); err != nil {
		t.Fatalf("WireGuard port taken while off: %v", err)
	} else {
		c.Close()
	}

	// On.
	code, status := b.call("POST", "/admin/enable", nil)
	if code != 200 || status["enabled"] != true || status["running"] != true {
		t.Fatalf("enable: %d %v", code, status)
	}
	if eps := status["endpoints"].([]any); len(eps) != 1 || eps[0] != fmt.Sprintf("127.0.0.1:%d", b.wgPort) {
		t.Fatalf("endpoints %v", eps)
	}

	// Pair with a link, then connect as the device.
	code, out := b.call("POST", "/admin/pairings", nil)
	if code != http.StatusCreated {
		t.Fatalf("create pairing: %d %v", code, out)
	}
	cfg := pairWithLink(t, out["link"].(string))
	if cfg.Address.String() != "10.79.0.2" || cfg.BoxName != "testbox" {
		t.Fatalf("config %+v", cfg)
	}
	tun := connect(t, cfg)
	http3 := tun.HTTPClient(3 * time.Second)

	// The UI relay: reaches the box's UI, marked as coming through the tunnel.
	if code, body, err := get(http3, layout.UIPort, "/settings"); err != nil || code != 200 || body != "tt-studio ui at /settings" {
		t.Fatalf("UI: %d %q %v", code, body, err)
	}
	if h := <-b.uiSeen; h.Get("X-TT-Remote") != "1" || h.Get("X-TT-Remote-Device") == "" {
		t.Fatalf("UI request headers %v", h)
	}
	// The LiteLLM relay: raw TCP to the box's port.
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	c, err := tun.Dial(ctx, layout.GatewayPort)
	if err != nil {
		t.Fatal(err)
	}
	io.WriteString(c, "hello")
	reply, _ := io.ReadAll(c)
	c.Close()
	if string(reply) != "echo: hello" {
		t.Fatalf("LiteLLM relay: %q", reply)
	}
	// Nothing else exists on A: the backend port, SSH, a model port.
	for _, port := range []uint16{8000, 22, 7000} {
		dctx, dcancel := context.WithTimeout(context.Background(), 1500*time.Millisecond)
		if c, err := tun.Dial(dctx, port); err == nil {
			c.Close()
			t.Errorf("reached A:%d", port)
		}
		dcancel()
	}

	// LAN pairing with a code and the owner's approval.
	_, out = b.call("POST", "/admin/pairings", nil)
	pairingID := out["pairing"].(map[string]any)["id"].(string)
	shortCode := out["pairing"].(map[string]any)["code"].(string)
	private2, public2, _ := pairing.Keypair()
	code, claim := b.call("POST", "/v1/pair/lan-claim", map[string]any{"code": shortCode, "public_key": public2,
		"device_name": "desk", "os": "Windows"}, "X-TT-Client-IP", "192.168.1.30")
	if code != 200 {
		t.Fatalf("claim: %d %v", code, claim)
	}
	if code, _ := b.call("POST", "/admin/pairings/"+pairingID+"/approve", nil); code != 200 {
		t.Fatal("approve failed")
	}
	_, poll := b.call("GET", "/v1/pair/lan-claim/"+claim["claim_id"].(string), nil, "X-TT-Client-IP", "192.168.1.30")
	raw, _ := json.Marshal(poll["provision"])
	var prov pairing.Provision
	if poll["state"] != "approved" || json.Unmarshal(raw, &prov) != nil {
		t.Fatalf("poll: %v", poll)
	}
	desk := connect(t, prov.Config(private2))
	if code, _, err := get(desk.HTTPClient(3*time.Second), layout.UIPort, "/"); err != nil || code != 200 {
		t.Fatalf("second device UI: %d %v", code, err)
	}
	<-b.uiSeen

	// Revoking the desk cuts it off; the laptop keeps working.
	_, devices := b.call("GET", "/admin/devices", nil)
	var deskID string
	for _, d := range devices["devices"].([]any) {
		if d.(map[string]any)["name"] == "desk" {
			deskID = d.(map[string]any)["id"].(string)
		}
	}
	if code, _ := b.call("DELETE", "/admin/devices/"+deskID, nil); code != 200 {
		t.Fatal("revoke failed")
	}
	time.Sleep(200 * time.Millisecond)
	if _, _, err := get(desk.HTTPClient(1500*time.Millisecond), layout.UIPort, "/"); err == nil {
		t.Fatal("a revoked device still reaches the UI")
	}
	if code, _, err := get(http3, layout.PairingPort, "/v1/ping"); err != nil || code != 200 {
		t.Fatalf("laptop after revoking the desk: %d %v", code, err)
	}

	// Off: the tunnel and the UDP port go; the laptop stays paired.
	if code, status := b.call("POST", "/admin/disable", nil); code != 200 || status["running"] != false || status["devices"].(float64) != 1 {
		t.Fatalf("disable: %d %v", code, status)
	}
	if _, _, err := get(tun.HTTPClient(1500*time.Millisecond), layout.PairingPort, "/v1/ping"); err == nil {
		t.Fatal("tunnel still answers after remote access was turned off")
	}
	if c, err := net.ListenPacket("udp4", fmt.Sprintf("0.0.0.0:%d", b.wgPort)); err != nil {
		t.Fatalf("WireGuard port still held after turning off: %v", err)
	} else {
		c.Close()
	}

	// On again: the same laptop config works without pairing again.
	if code, _ := b.call("POST", "/admin/enable", nil); code != 200 {
		t.Fatal("re-enable failed")
	}
	again := connect(t, cfg)
	if code, _, err := get(again.HTTPClient(3*time.Second), layout.UIPort, "/"); err != nil || code != 200 {
		t.Fatalf("after re-enable: %d %v", code, err)
	}
}

func TestEnableReportsABusyPort(t *testing.T) {
	b := newBox(t)
	busy, err := net.ListenPacket("udp4", fmt.Sprintf("0.0.0.0:%d", b.wgPort))
	if err != nil {
		t.Fatal(err)
	}
	defer busy.Close()
	code, out := b.call("POST", "/admin/enable", nil)
	if code != http.StatusConflict || !strings.Contains(fmt.Sprint(out["error"]), "in use") {
		t.Fatalf("busy port: %d %v", code, out)
	}
	if _, status := b.call("GET", "/admin/status", nil); status["enabled"] != false {
		t.Fatalf("enabled after a failed start: %v", status)
	}
}
