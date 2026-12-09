// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package pairing

import (
	"net/netip"
	"strings"
	"testing"
	"time"
)

func TestLinkRoundTripAndTolerance(t *testing.T) {
	_, server, _ := Keypair()
	boot, _, _ := Keypair()
	l := Link{
		Version: LinkVersion, BoxName: "node5", BoxID: BoxID(server), Endpoints: []string{"192.168.50.11:27343", "box.example.net:27343"},
		ServerPublicKey: server, BootstrapKey: boot, BootstrapAddr: netip.MustParseAddr("10.79.0.200"),
		PairingID: "abc123", Secret: strings.Repeat("ab", 16), Expires: time.Now().Add(time.Minute).Unix(),
	}
	encoded := l.Encode()
	if !strings.HasPrefix(encoded, LinkScheme) {
		t.Fatal(encoded)
	}
	// Copy-paste can wrap the link and add spaces.
	wrapped := encoded[:30] + "\n  " + encoded[30:] + " \n"
	got, err := ParseLink(wrapped)
	if err != nil || got.BoxName != "node5" || got.ServerPublicKey != server || got.BootstrapKey != boot ||
		got.BootstrapAddr != l.BootstrapAddr || len(got.Endpoints) != 2 || got.Expired(time.Now()) {
		t.Fatalf("ParseLink = %+v, %v", got, err)
	}
	for _, bad := range []string{"", "https://example.com", LinkScheme + "!!!", LinkScheme + "e30"} {
		if _, err := ParseLink(bad); err == nil {
			t.Errorf("ParseLink(%q) accepted", bad)
		}
	}
	l.Version = 9
	if _, err := ParseLink(l.Encode()); err == nil || !strings.Contains(err.Error(), "version 9") {
		t.Errorf("future version: %v", err)
	}
}

func TestShortCodes(t *testing.T) {
	seen := map[string]bool{}
	for range 200 {
		c, err := NewShortCode()
		if err != nil || len(c) != CodeLength || NormalizeCode(c) != c {
			t.Fatalf("NewShortCode = %q, %v", c, err)
		}
		seen[c] = true
	}
	if len(seen) < 199 {
		t.Fatalf("codes repeat: %d unique of 200", len(seen))
	}
	cases := map[string]string{
		"7K2M-9QXZ":  "7K2M9QXZ",
		"7k2m 9qxz":  "7K2M9QXZ",
		"OI2L-9QXZ":  "0121" + "9QXZ",
		"7K2M9QX":    "",
		"7K2M-9QXZU": "",
		"7K2M-9QX!":  "",
	}
	for in, want := range cases {
		if got := NormalizeCode(in); got != want {
			t.Errorf("NormalizeCode(%q) = %q, want %q", in, got, want)
		}
	}
	if FormatCode("7K2M9QXZ") != "7K2M-9QXZ" {
		t.Error("FormatCode")
	}
}

func TestConfirmationBindsBothKeysAndTheCode(t *testing.T) {
	_, server, _ := Keypair()
	_, device, _ := Keypair()
	_, attacker, _ := Keypair()
	n := Confirmation(server, device, "7K2M-9QXZ")
	if len(n) != 6 || Confirmation(server, device, "7k2m9qxz") != n {
		t.Fatalf("confirmation %q not stable across code formatting", n)
	}
	// A man in the middle that swaps either key changes the number (a 1-in-a-million collision per check).
	if Confirmation(attacker, device, "7K2M9QXZ") == n {
		t.Fatal("swapping the server key kept the number")
	}
	if Confirmation(server, attacker, "7K2M9QXZ") == n {
		t.Fatal("swapping the device key kept the number")
	}
	if Confirmation(server, device, "7K2M9QXY") == n {
		t.Fatal("a different code kept the number")
	}
	if FormatConfirmation("482913") != "482 913" {
		t.Error("FormatConfirmation")
	}
}

func TestProvisionRevisionChangesWithFields(t *testing.T) {
	_, server, _ := Keypair()
	p := Provision{DeviceID: "d1", ServerPublicKey: server, Address: netip.MustParseAddr("10.79.0.2"),
		Origin: netip.MustParseAddr("10.79.0.1"), Endpoints: []string{"a:1"}, MTU: 1280}
	r := p.ComputeRevision()
	p.Endpoints = []string{"a:1", "b:2"}
	if p.ComputeRevision() == r {
		t.Fatal("revision ignores endpoints")
	}
}
