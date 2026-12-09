// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Command desktop-sim is the end-to-end test of TT-Studio remote access. Run it on another machine than the box. It
// pairs like the desktop app (with a link, or with a short code on the LAN), then checks
// what the tunnel reaches:
//
//	desktop-sim --link LINK
//	desktop-sim --lan HOST[:3000] --code CODE        (approve on the box when it prints the confirmation number)
//
// It prints one JSON report and exits non-zero if any check fails.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/tenstorrent/tt-studio/remote-access/client"
	"github.com/tenstorrent/tt-studio/remote-access/internal/layout"
	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

type check struct {
	Name   string `json:"name"`
	OK     bool   `json:"ok"`
	Detail string `json:"detail,omitempty"`
}

var checks []check

func record(name string, ok bool, detail string) {
	checks = append(checks, check{name, ok, detail})
	mark := "PASS"
	if !ok {
		mark = "FAIL"
	}
	fmt.Fprintf(os.Stderr, "%s  %s  %s\n", mark, name, detail)
}

func main() {
	link := flag.String("link", "", "pairing link")
	lan := flag.String("lan", "", "box LAN address for short-code pairing")
	code := flag.String("code", "", "short code")
	name := flag.String("name", "desktop-sim", "device name")
	unlink := flag.Bool("unlink", true, "unlink at the end")
	flag.Parse()
	ctx := context.Background()

	var cfg pairing.DeviceConfig
	var err error
	switch {
	case *link != "":
		cfg, err = pairLink(ctx, *link, *name)
	case *lan != "" && *code != "":
		cfg, err = pairLAN(*lan, *code, *name)
	default:
		fmt.Fprintln(os.Stderr, "use --link LINK or --lan HOST --code CODE")
		os.Exit(2)
	}
	record("pair", err == nil, errText(err))
	if err != nil {
		report(1)
	}
	record("provision: address in device range", layout.IsDevice(cfg.Address), cfg.Address.String())

	var t client.Tunnel
	defer t.Stop()
	used, err := t.ConnectAny(ctx, client.SpecFor(cfg, ""), cfg.Endpoints, 6*time.Second, func(c *http.Client) error {
		resp, err := c.Get(client.OriginURL(layout.Origin, layout.PairingPort, "/v1/ping"))
		if err != nil {
			return err
		}
		resp.Body.Close()
		if resp.StatusCode != 200 {
			return errors.New(resp.Status)
		}
		return nil
	})
	record("tunnel up with the device's own key", err == nil, "endpoint "+used+" "+errText(err))
	if err != nil {
		report(1)
	}

	hc := t.HTTPClient(10 * time.Second)
	get := func(port uint16, path string) (int, string, error) {
		resp, err := hc.Get(client.OriginURL(layout.Origin, port, path))
		if err != nil {
			return 0, "", err
		}
		defer resp.Body.Close()
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
		return resp.StatusCode, string(body), nil
	}
	status, body, err := get(layout.UIPort, "/")
	record("UI (A:3000) serves TT-Studio", err == nil && status == 200 && strings.Contains(strings.ToLower(body), "<html"),
		fmt.Sprintf("status %d %s", status, errText(err)))
	status, body, err = get(layout.UIPort, "/up/")
	record("UI proxy reaches the backend (/up/)", err == nil && status == 200, fmt.Sprintf("status %d %s", status, errText(err)))
	status, _, err = get(layout.GatewayPort, "/health/liveliness")
	record("LiteLLM gateway (A:4000) answers", err == nil && status > 0 && status < 500, fmt.Sprintf("status %d %s", status, errText(err)))

	// Ports that must not be reachable: nothing listens on them on A, so the dial fails.
	for _, p := range []uint16{8000, 8001, 8002, 8080, 8111, 20000, 22} {
		dctx, cancel := context.WithTimeout(ctx, 2*time.Second)
		c, err := t.Dial(dctx, p)
		cancel()
		if err == nil {
			c.Close()
		}
		record(fmt.Sprintf("A:%d unreachable", p), err != nil, errText(err))
	}

	if *unlink {
		resp, err := hc.Post(client.OriginURL(layout.Origin, layout.PairingPort, "/v1/devices/self/unlink"), "application/json", nil)
		if err == nil {
			resp.Body.Close()
		}
		record("unlink", err == nil && resp.StatusCode == 200, errText(err))
		time.Sleep(3 * time.Second) // one reconcile
		dctx, cancel := context.WithTimeout(ctx, 4*time.Second)
		c, err := t.Dial(dctx, layout.UIPort)
		cancel()
		if err == nil {
			// The peer may still hold an open session for a moment; a request must fail at the gate.
			c.Close()
			_, _, gerr := get(layout.UIPort, "/")
			record("after unlink: no access", gerr != nil, errText(gerr))
		} else {
			record("after unlink: no access", true, errText(err))
		}
	}
	report(0)
}

func errText(err error) string {
	if err == nil {
		return ""
	}
	return err.Error()
}

func report(code int) {
	failed := 0
	for _, c := range checks {
		if !c.OK {
			failed++
		}
	}
	_ = json.NewEncoder(os.Stdout).Encode(map[string]any{"checks": checks, "failed": failed})
	if failed > 0 || code != 0 {
		os.Exit(1)
	}
	os.Exit(0)
}

func pairLink(ctx context.Context, text, name string) (pairing.DeviceConfig, error) {
	link, err := pairing.ParseLink(text)
	if err != nil {
		return pairing.DeviceConfig{}, err
	}
	private, public, _ := pairing.Keypair()
	var t client.Tunnel
	defer t.Stop()
	base := client.Spec{PrivateKey: link.BootstrapKey, ServerPublicKey: link.ServerPublicKey, Address: link.BootstrapAddr, Origin: layout.Origin, MTU: layout.MTU}
	var prov pairing.Provision
	complete := func(c *http.Client) error {
		body, _ := json.Marshal(map[string]any{"pairing_id": link.PairingID, "secret": link.Secret, "public_key": public, "device_name": name, "os": "sim"})
		resp, err := c.Post(client.OriginURL(layout.Origin, layout.PairingPort, "/v1/pair/complete"), "application/json", bytes.NewReader(body))
		if err != nil {
			return err
		}
		defer resp.Body.Close()
		if resp.StatusCode != 200 {
			b, _ := io.ReadAll(resp.Body)
			return fmt.Errorf("%s %s", resp.Status, b)
		}
		return json.NewDecoder(resp.Body).Decode(&prov)
	}
	used, err := t.ConnectAny(ctx, base, link.Endpoints, 6*time.Second, complete)
	if err != nil {
		return pairing.DeviceConfig{}, err
	}
	record("bootstrap tunnel up", true, "endpoint "+used)
	// The bootstrap peer may reach only the pairing API.
	dctx, cancel := context.WithTimeout(ctx, 2*time.Second)
	c, derr := t.Dial(dctx, layout.UIPort)
	cancel()
	if derr == nil {
		c.Close()
	}
	record("bootstrap peer can't reach the UI", derr != nil, errText(derr))
	// Single use: a second completion with the same link fails.
	err2 := complete(t.HTTPClient(6 * time.Second))
	record("link is single use", err2 != nil, errText(err2))
	return prov.Config(private), nil
}

func pairLAN(host, code, name string) (pairing.DeviceConfig, error) {
	base := pairing.LANAPIBase(host)
	private, public, _ := pairing.Keypair()
	hc := &http.Client{Timeout: 8 * time.Second}
	body, _ := json.Marshal(map[string]any{"code": code, "public_key": public, "device_name": name, "os": "sim"})
	resp, err := hc.Post(base+"/v1/pair/lan-claim", "application/json", bytes.NewReader(body))
	if err != nil {
		return pairing.DeviceConfig{}, err
	}
	var claim struct {
		ClaimID         string      `json:"claim_id"`
		Confirmation    string      `json:"confirmation"`
		ServerPublicKey pairing.Key `json:"server_public_key"`
		Error           string      `json:"error"`
	}
	json.NewDecoder(resp.Body).Decode(&claim)
	resp.Body.Close()
	if resp.StatusCode != 200 {
		return pairing.DeviceConfig{}, fmt.Errorf("claim: %s %s", resp.Status, claim.Error)
	}
	mine := pairing.Confirmation(claim.ServerPublicKey, public, code)
	record("confirmation computed locally matches the box's", mine == claim.Confirmation, pairing.FormatConfirmation(mine))
	fmt.Fprintf(os.Stderr, "\n  >>> confirmation %s: approve it on the box <<<\n\n", pairing.FormatConfirmation(mine))
	for range 200 {
		time.Sleep(1500 * time.Millisecond)
		resp, err := hc.Get(base + "/v1/pair/lan-claim/" + claim.ClaimID)
		if err != nil {
			continue
		}
		var poll struct {
			State     string             `json:"state"`
			Provision *pairing.Provision `json:"provision"`
		}
		json.NewDecoder(resp.Body).Decode(&poll)
		resp.Body.Close()
		switch poll.State {
		case "approved":
			if poll.Provision.ServerPublicKey != claim.ServerPublicKey {
				return pairing.DeviceConfig{}, errors.New("box key changed")
			}
			return poll.Provision.Config(private), nil
		case "rejected", "expired":
			return pairing.DeviceConfig{}, errors.New(poll.State)
		}
	}
	return pairing.DeviceConfig{}, errors.New("timed out waiting for approval")
}
