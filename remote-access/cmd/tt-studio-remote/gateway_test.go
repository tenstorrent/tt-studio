// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

type fixture struct {
	t     *testing.T
	g     *Gateway
	now   time.Time
	kicks atomic.Int32
}

func newFixture(t *testing.T) *fixture {
	f := &fixture{t: t, now: time.Unix(1_800_000_000, 0)}
	g, err := NewGateway(Config{StateDir: t.TempDir(), Hostname: "node5"})
	if err != nil {
		t.Fatal(err)
	}
	g.pairings = NewPairings(g.Box, g.store, func() { f.kicks.Add(1) }, func() time.Time { return f.now })
	// Remote access "on" without a real tunnel: pairing only needs the box's endpoints.
	g.box.Store(&Box{Name: "node5", ID: g.Box().ID, PublicKey: g.public, Endpoints: []string{"192.168.50.11:27343"}})
	f.g = g
	return f
}

func (f *fixture) do(h http.Handler, method, path, source string, body any, header ...string) (int, map[string]any) {
	var buf bytes.Buffer
	if body != nil {
		_ = json.NewEncoder(&buf).Encode(body)
	}
	r := httptest.NewRequest(method, path, &buf)
	r.RemoteAddr = source
	for i := 0; i+1 < len(header); i += 2 {
		r.Header.Set(header[i], header[i+1])
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	var out map[string]any
	_ = json.Unmarshal(w.Body.Bytes(), &out)
	return w.Code, out
}

func (f *fixture) admin() http.Handler { return f.g.AdminAPI() }

// lan calls the LAN pairing API as the backend does for a caller at ip.
func (f *fixture) lan(method, path, ip string, body any) (int, map[string]any) {
	return f.do(f.admin(), method, path, "@", body, "X-TT-Client-IP", ip)
}

func (f *fixture) createPairing() (pairing.Link, string) {
	code, out := f.do(f.admin(), "POST", "/admin/pairings", "@", nil)
	if code != http.StatusCreated {
		f.t.Fatalf("create pairing: %d %v", code, out)
	}
	link, err := pairing.ParseLink(out["link"].(string))
	if err != nil {
		f.t.Fatal(err)
	}
	shortCode := out["pairing"].(map[string]any)["code"].(string)
	return link, shortCode
}

func TestPairingNeedsRemoteAccessOn(t *testing.T) {
	f := newFixture(t)
	f.g.publishBox() // back to the real state: off, no endpoints
	if code, out := f.do(f.admin(), "POST", "/admin/pairings", "@", nil); code != http.StatusConflict {
		t.Fatalf("pairing while off: %d %v", code, out)
	}
	_, pub, _ := pairing.Keypair()
	if code, _ := f.lan("POST", "/v1/pair/lan-claim", "192.168.50.20", lanClaimRequest{Code: "0000-0000", PublicKey: pub, DeviceName: "x", OS: "y"}); code != http.StatusServiceUnavailable {
		t.Fatalf("LAN claim while off: %d", code)
	}
	code, out := f.do(f.admin(), "GET", "/admin/status", "@", nil)
	if code != 200 || out["enabled"] != false || out["running"] != false || out["box_name"] != "node5" || out["wg_port"].(float64) != 27343 {
		t.Fatalf("status: %d %v", code, out)
	}
}

func TestHostFactsComeFromTheDiscoveryHelper(t *testing.T) {
	f := newFixture(t)
	f.g.cfg.Hostname = "container-id"
	for _, bad := range []string{"8.8.8.8", "10.79.0.1x", "", "fd00::1"} {
		if code, _ := f.do(f.admin(), "POST", "/admin/host", "@", map[string]any{"address": bad, "hostname": "node5"}); code != http.StatusBadRequest {
			t.Errorf("%q accepted", bad)
		}
	}
	code, out := f.do(f.admin(), "POST", "/admin/host", "@", map[string]any{"address": "192.168.50.11", "hostname": "node5"})
	if code != 200 || out["lan_address"] != "192.168.50.11" || out["box_name"] != "node5" {
		t.Fatalf("report: %d %v", code, out)
	}
	if _, out := f.do(f.admin(), "GET", "/admin/status", "@", nil); out["lan_address"] != "192.168.50.11" || out["box_name"] != "node5" {
		t.Fatalf("status: %v", out)
	}
	// Fixed values (TT_REMOTE_LAN_ADDRESS, TT_REMOTE_BOX_NAME) win over reports, and so does the owner's name.
	fixed, _ := NewGateway(Config{StateDir: t.TempDir(), Hostname: "lab", FixedName: true, LANAddress: "10.0.0.9"})
	fixed.SetHost(netip.MustParseAddr("192.168.1.2"), "node5")
	if fixed.LANAddress() != "10.0.0.9" || fixed.Box().Name != "lab" {
		t.Fatalf("fixed values replaced: %s %s", fixed.LANAddress(), fixed.Box().Name)
	}
	_ = f.g.Update(SettingsChange{BoxName: ptr("Eric's box")})
	f.g.SetHost(netip.MustParseAddr("192.168.50.11"), "node5")
	if f.g.Box().Name != "Eric's box" {
		t.Fatalf("the owner's name was replaced: %s", f.g.Box().Name)
	}
}

func ptr[T any](v T) *T { return &v }

func TestSettingsValidation(t *testing.T) {
	f := newFixture(t)
	for _, body := range []map[string]any{
		{"public_endpoint": "not a host!"}, {"public_endpoint": "example.com:0"}, {"box_name": strings.Repeat("x", 65)},
		{"wg_port": 51820}, {"surprise": 1},
	} {
		if code, out := f.do(f.admin(), "PATCH", "/admin/settings", "@", body); code != http.StatusBadRequest {
			t.Errorf("%v: %d %v", body, code, out)
		}
	}
	for _, ep := range []string{"", "box.example.com", "box.example.com:51820", "203.0.113.7", "[2001:db8::1]:27343"} {
		if code, out := f.do(f.admin(), "PATCH", "/admin/settings", "@", map[string]any{"public_endpoint": ep}); code != 200 || out["public_endpoint"] != ep {
			t.Errorf("%q: %d %v", ep, code, out)
		}
	}
	code, out := f.do(f.admin(), "PATCH", "/admin/settings", "@", map[string]any{"box_name": "lab box"})
	if code != 200 || out["box_name"] != "lab box" || out["enabled"] != false {
		t.Fatalf("rename: %d %v", code, out)
	}
	reopened, err := NewGateway(f.g.cfg)
	if err != nil || reopened.Box().Name != "lab box" {
		t.Fatalf("settings not kept: %v %q", err, reopened.Box().Name)
	}
}

func TestLinkPairingHappyPathAndPeerSet(t *testing.T) {
	f := newFixture(t)
	link, _ := f.createPairing()
	if link.BoxName != "node5" || link.Endpoints[0] != "192.168.50.11:27343" || link.ServerPublicKey != f.g.Box().PublicKey {
		t.Fatalf("link = %+v", link)
	}
	bootPub, _ := pairing.PublicKey(link.BootstrapKey)
	if f.g.pairings.BootstrapPeers()[bootPub] != link.BootstrapAddr {
		t.Fatal("open pairing's bootstrap peer missing from the peer set")
	}
	_, devicePub, _ := pairing.Keypair()
	source := link.BootstrapAddr.String() + ":40000"
	req := completeRequest{PairingID: link.PairingID, Secret: link.Secret, PublicKey: devicePub, DeviceName: "Eric's laptop", OS: "macOS"}
	code, out := f.do(f.g.TunnelAPI(), "POST", "/v1/pair/complete", source, req)
	if code != 200 || out["address"] != "10.79.0.2" || out["origin"] != "10.79.0.1" || out["mtu"].(float64) != 1280 {
		t.Fatalf("complete: %d %v", code, out)
	}
	// The bootstrap peer lingers briefly so the answer above reaches the device, then goes.
	if len(f.g.pairings.BootstrapPeers()) != 1 {
		t.Fatal("bootstrap peer dropped before its answer could be delivered")
	}
	kicks := f.kicks.Load()
	f.now = f.now.Add(bootstrapGrace)
	f.g.pairings.Sweep()
	if len(f.g.pairings.BootstrapPeers()) != 0 || f.kicks.Load() == kicks {
		t.Fatal("bootstrap peer still wanted after the grace period")
	}
	if f.g.store.Peers()[devicePub].String() != "10.79.0.2" {
		t.Fatal("device not in the peer set")
	}
	// Single use.
	if code, _ := f.do(f.g.TunnelAPI(), "POST", "/v1/pair/complete", source, req); code != http.StatusForbidden {
		t.Fatalf("reuse: %d", code)
	}
	// The paired device can ping; others can't.
	if code, out := f.do(f.g.TunnelAPI(), "GET", "/v1/ping", "10.79.0.2:41000", nil); code != 200 || out["box_name"] != "node5" {
		t.Fatalf("ping: %d %v", code, out)
	}
	if code, _ := f.do(f.g.TunnelAPI(), "GET", "/v1/ping", "10.79.0.3:41000", nil); code != http.StatusForbidden {
		t.Fatalf("unknown device ping: %d", code)
	}
}

func TestLinkPairingRefusals(t *testing.T) {
	f := newFixture(t)
	link, _ := f.createPairing()
	bootPub, _ := pairing.PublicKey(link.BootstrapKey)
	_, devicePub, _ := pairing.Keypair()
	good := completeRequest{PairingID: link.PairingID, Secret: link.Secret, PublicKey: devicePub, DeviceName: "laptop", OS: "linux"}
	source := link.BootstrapAddr.String() + ":40000"
	cases := map[string]struct {
		source string
		edit   func(*completeRequest)
		want   int
	}{
		"from a device address":   {"10.79.0.2:40000", nil, http.StatusForbidden},
		"from another bootstrap":  {"10.79.0.201:40000", nil, http.StatusForbidden},
		"from the LAN":            {"192.168.50.20:40000", nil, http.StatusForbidden},
		"wrong secret":            {source, func(r *completeRequest) { r.Secret = strings.Repeat("0", 32) }, http.StatusForbidden},
		"unknown pairing":         {source, func(r *completeRequest) { r.PairingID = "nope" }, http.StatusForbidden},
		"keeps the bootstrap key": {source, func(r *completeRequest) { r.PublicKey = bootPub }, http.StatusBadRequest},
		"no name":                 {source, func(r *completeRequest) { r.DeviceName = "" }, http.StatusBadRequest},
	}
	for name, c := range cases {
		req := good
		if c.edit != nil {
			c.edit(&req)
		}
		if code, out := f.do(f.g.TunnelAPI(), "POST", "/v1/pair/complete", c.source, req); code != c.want {
			t.Errorf("%s: %d %v", name, code, out)
		}
	}
	// Still usable after the refusals, until it expires.
	f.now = f.now.Add(pairingTTL)
	if code, _ := f.do(f.g.TunnelAPI(), "POST", "/v1/pair/complete", source, good); code != http.StatusForbidden {
		t.Fatalf("expired: %d", code)
	}
	if len(f.g.pairings.BootstrapPeers()) != 0 {
		t.Fatal("expired pairing keeps its bootstrap peer")
	}
}

func TestLANPairingWithApproval(t *testing.T) {
	f := newFixture(t)
	link, shortCode := f.createPairing()
	_, devicePub, _ := pairing.Keypair()
	claim := lanClaimRequest{Code: strings.ToLower(shortCode), PublicKey: devicePub, DeviceName: "workstation", OS: "linux"}
	code, out := f.lan("POST", "/v1/pair/lan-claim", "192.168.50.20", claim)
	if code != 200 {
		t.Fatalf("claim: %d %v", code, out)
	}
	confirmation := out["confirmation"].(string)
	if confirmation != pairing.Confirmation(f.g.Box().PublicKey, devicePub, shortCode) {
		t.Fatal("confirmation doesn't bind the box key, device key and code")
	}
	claimID := out["claim_id"].(string)
	// The link is spent once a LAN claim is made.
	if len(f.g.pairings.BootstrapPeers()) != 0 {
		t.Fatal("link's bootstrap peer still wanted after a LAN claim")
	}
	// The owner sees the same number.
	_, out = f.do(f.admin(), "GET", "/admin/pairings/"+link.PairingID, "@", nil)
	shown := out["pairing"].(map[string]any)["claim"].(map[string]any)["confirmation"].(string)
	if shown != pairing.FormatConfirmation(confirmation) {
		t.Fatalf("owner sees %q, device %q", shown, confirmation)
	}
	if _, out = f.lan("GET", "/v1/pair/lan-claim/"+claimID, "192.168.50.20", nil); out["state"] != "pending" {
		t.Fatalf("before approval: %v", out)
	}
	if code, out := f.do(f.admin(), "POST", "/admin/pairings/"+link.PairingID+"/approve", "@", nil); code != 200 {
		t.Fatalf("approve: %d %v", code, out)
	}
	_, out = f.lan("GET", "/v1/pair/lan-claim/"+claimID, "192.168.50.20", nil)
	prov, _ := out["provision"].(map[string]any)
	if out["state"] != "approved" || prov["address"] != "10.79.0.2" || prov["server_public_key"] != f.g.Box().PublicKey.String() {
		t.Fatalf("after approval: %v", out)
	}
	// The same code can't be claimed again.
	_, other, _ := pairing.Keypair()
	claim.PublicKey = other
	if code, _ := f.lan("POST", "/v1/pair/lan-claim", "192.168.50.21", claim); code != http.StatusForbidden {
		t.Fatalf("second claim: %d", code)
	}
}

func TestLANPairingRejectAndGuards(t *testing.T) {
	f := newFixture(t)
	link, shortCode := f.createPairing()
	_, devicePub, _ := pairing.Keypair()
	claim := lanClaimRequest{Code: shortCode, PublicKey: devicePub, DeviceName: "x", OS: "linux"}
	for _, source := range []string{"10.79.0.2", "10.79.0.200", "8.8.8.8", "2001:db8::1", ""} {
		if code, _ := f.lan("POST", "/v1/pair/lan-claim", source, claim); code != http.StatusForbidden {
			t.Errorf("source %s: %d", source, code)
		}
	}
	code, out := f.lan("POST", "/v1/pair/lan-claim", "10.0.0.7", claim)
	if code != 200 {
		t.Fatalf("claim: %d %v", code, out)
	}
	claimID := out["claim_id"].(string)
	f.do(f.admin(), "POST", "/admin/pairings/"+link.PairingID+"/reject", "@", nil)
	if _, out = f.lan("GET", "/v1/pair/lan-claim/"+claimID, "10.0.0.7", nil); out["state"] != "rejected" {
		t.Fatalf("rejected claim polls as %v", out)
	}
	if len(f.g.store.List()) != 0 {
		t.Fatal("a rejected claim paired a device")
	}
}

func TestLANClaimRateLimit(t *testing.T) {
	f := newFixture(t)
	f.createPairing()
	_, devicePub, _ := pairing.Keypair()
	limited := false
	for i := range claimsPerMinute + 2 {
		code, _ := f.lan("POST", "/v1/pair/lan-claim", "192.168.1.9",
			lanClaimRequest{Code: "0000-000" + string(rune('0'+i%10)), PublicKey: devicePub, DeviceName: "x", OS: "y"})
		if code == http.StatusTooManyRequests {
			limited = true
		}
	}
	if !limited {
		t.Fatal("wrong codes were never rate limited")
	}
	f.now = f.now.Add(time.Minute)
	if code, _ := f.lan("POST", "/v1/pair/lan-claim", "192.168.1.9",
		lanClaimRequest{Code: "0000-0000", PublicKey: devicePub, DeviceName: "x", OS: "y"}); code == http.StatusTooManyRequests {
		t.Fatal("rate limit didn't reset after a minute")
	}
}

func TestRevokeRemovesThePeerAndGate(t *testing.T) {
	f := newFixture(t)
	_, pub, _ := pairing.Keypair()
	d, err := f.g.store.Add("laptop", "linux", pub, "link", f.now)
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := f.g.deviceGate(addrOf("10.79.0.2:5555")); !ok {
		t.Fatal("gate refuses a paired device")
	}
	for _, src := range []string{"10.79.0.3:1", "10.79.0.200:1", "192.168.50.20:1"} {
		if _, ok := f.g.deviceGate(addrOf(src)); ok {
			t.Errorf("gate admits %s", src)
		}
	}
	if code, _ := f.do(f.admin(), "DELETE", "/admin/devices/"+d.ID, "@", nil); code != 200 {
		t.Fatal("revoke failed")
	}
	if len(f.g.store.Peers()) != 0 {
		t.Fatal("revoked device still in the peer set")
	}
	if _, ok := f.g.deviceGate(addrOf("10.79.0.2:5555")); ok {
		t.Fatal("gate admits a revoked device")
	}
}

func TestStorePersistsAndAllocates(t *testing.T) {
	dir := t.TempDir()
	s, _ := OpenStore(dir)
	var keys []pairing.Key
	for range 3 {
		_, k, _ := pairing.Keypair()
		keys = append(keys, k)
		if _, err := s.Add("d", "linux", k, "lan", time.Now()); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := s.Add("dup", "linux", keys[0], "lan", time.Now()); err != errKeyInUse {
		t.Fatalf("duplicate key: %v", err)
	}
	reopened, err := OpenStore(dir)
	if err != nil || len(reopened.List()) != 3 {
		t.Fatalf("reopen: %v, %d", err, len(reopened.List()))
	}
	addresses := map[string]bool{}
	for _, d := range reopened.List() {
		addresses[d.Address.String()] = true
	}
	if !addresses["10.79.0.2"] || !addresses["10.79.0.4"] {
		t.Fatalf("addresses %v", addresses)
	}
}
