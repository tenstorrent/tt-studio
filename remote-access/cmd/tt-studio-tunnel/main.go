// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Command tt-studio-tunnel is the TT-Studio desktop app's tunnel sidecar. It speaks NDJSON on stdout (one event per
// line, the desktop launcher's style) and never logs keys, links, codes or secrets.
//
//	tt-studio-tunnel discover [--timeout 3s]
//	tt-studio-tunnel pair --link LINK --name NAME [--os OS]                      (link from anywhere)
//	tt-studio-tunnel pair-lan --host HOST[:3000] --code CODE --name NAME [--os OS] (short code on the LAN)
//	tt-studio-tunnel up --config - [--forward 3000,4000,3080-3099] [--bind 127.0.0.1]
//	tt-studio-tunnel unlink --config -
//
// `pair` and `pair-lan` end with a `paired` event carrying the device config (including its private key) for the
// app to keep in the OS keychain; `up` and `unlink` read that config from stdin (or a file), so it never needs to
// be written to disk.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/signal"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/tenstorrent/tt-studio/remote-access/client"
	"github.com/tenstorrent/tt-studio/remote-access/internal/layout"
	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

var out = json.NewEncoder(os.Stdout)
var outMu sync.Mutex

func emit(event string, fields map[string]any) {
	if fields == nil {
		fields = map[string]any{}
	}
	fields["event"] = event
	fields["ts"] = time.Now().UTC().Format(time.RFC3339)
	outMu.Lock()
	_ = out.Encode(fields)
	outMu.Unlock()
}

func fail(err error) int {
	emit("error", map[string]any{"message": err.Error()})
	return 1
}

func defaultOS() string {
	switch runtime.GOOS {
	case "darwin":
		return "macOS"
	case "windows":
		return "Windows"
	default:
		return strings.ToUpper(runtime.GOOS[:1]) + runtime.GOOS[1:]
	}
}

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: tt-studio-tunnel discover|pair|pair-lan|up|unlink|keypair [flags]")
		os.Exit(2)
	}
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	var code int
	switch os.Args[1] {
	case "keypair":
		code = cmdKeypair()
	case "discover":
		code = cmdDiscover(ctx, os.Args[2:])
	case "pair":
		code = cmdPair(ctx, os.Args[2:])
	case "pair-lan":
		code = cmdPairLAN(ctx, os.Args[2:])
	case "up":
		code = cmdUp(ctx, os.Args[2:])
	case "unlink":
		code = cmdUnlink(ctx, os.Args[2:])
	default:
		fmt.Fprintf(os.Stderr, "unknown command %q\n", os.Args[1])
		code = 2
	}
	os.Exit(code)
}

func cmdKeypair() int {
	private, public, err := pairing.Keypair()
	if err != nil {
		return fail(err)
	}
	emit("keypair", map[string]any{"private_key": private, "public_key": public})
	return 0
}

// --- pair with a link ----------------------------------------------------------------------------------------

func cmdPair(ctx context.Context, args []string) int {
	fs := flag.NewFlagSet("pair", flag.ContinueOnError)
	linkText := fs.String("link", "", "pairing link (or - to read it from stdin)")
	name := fs.String("name", "", "this device's name, shown on the box")
	osName := fs.String("os", defaultOS(), "operating system label")
	if err := fs.Parse(args); err != nil {
		return 2
	}
	text := *linkText
	if text == "-" {
		raw, _ := io.ReadAll(io.LimitReader(os.Stdin, 8<<10))
		text = string(raw)
	}
	link, err := pairing.ParseLink(text)
	if err != nil {
		return fail(err)
	}
	if link.Expired(time.Now()) {
		return fail(errors.New("this pairing link has expired; generate a new one in TT-Studio Settings → Pair a device"))
	}
	emit("link", map[string]any{"box_name": link.BoxName, "box_id": link.BoxID, "endpoints": link.Endpoints,
		"server_key_fingerprint": pairing.BoxID(link.ServerPublicKey)})

	private, public, err := pairing.Keypair()
	if err != nil {
		return fail(err)
	}
	// Bring the tunnel up as the link's one-use bootstrap peer; it can reach only the pairing API.
	var t client.Tunnel
	defer t.Stop()
	base := client.Spec{PrivateKey: link.BootstrapKey, ServerPublicKey: link.ServerPublicKey,
		Address: link.BootstrapAddr, Origin: layout.Origin, MTU: layout.MTU}
	var prov pairing.Provision
	used, err := t.ConnectAny(ctx, base, link.Endpoints, 6*time.Second, func(c *http.Client) error {
		body, _ := json.Marshal(map[string]any{"pairing_id": link.PairingID, "secret": link.Secret,
			"public_key": public, "device_name": *name, "os": *osName})
		resp, err := c.Post(client.OriginURL(layout.Origin, layout.PairingPort, "/v1/pair/complete"), "application/json", bytes.NewReader(body))
		if err != nil {
			return err
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return apiError(resp)
		}
		return json.NewDecoder(resp.Body).Decode(&prov)
	})
	if err != nil {
		return fail(err)
	}
	if prov.ServerPublicKey != link.ServerPublicKey {
		return fail(errors.New("the box answered with a different key than the link: refusing"))
	}
	emit("paired", map[string]any{"via": "link", "endpoint": used, "config": prov.Config(private)})
	return 0
}

// --- pair with a short code on the LAN -------------------------------------------------------------------------

func cmdPairLAN(ctx context.Context, args []string) int {
	fs := flag.NewFlagSet("pair-lan", flag.ContinueOnError)
	host := fs.String("host", "", "the box's LAN address (from discover), optionally :port (default 3000, the TT-Studio port)")
	code := fs.String("code", "", "the short code shown in TT-Studio Settings → Pair a device")
	name := fs.String("name", "", "this device's name, shown on the box")
	osName := fs.String("os", defaultOS(), "operating system label")
	wait := fs.Duration("wait", 5*time.Minute, "how long to wait for the box to approve")
	if err := fs.Parse(args); err != nil {
		return 2
	}
	normalized := pairing.NormalizeCode(*code)
	if normalized == "" {
		return fail(errors.New("that isn't a pairing code (8 characters, like 7K2M-9QXZ)"))
	}
	base := pairing.LANAPIBase(*host)
	httpc := &http.Client{Timeout: 8 * time.Second}

	private, public, err := pairing.Keypair()
	if err != nil {
		return fail(err)
	}
	body, _ := json.Marshal(map[string]any{"code": normalized, "public_key": public, "device_name": *name, "os": *osName})
	resp, err := httpc.Post(base+"/v1/pair/lan-claim", "application/json", bytes.NewReader(body))
	if err != nil {
		return fail(fmt.Errorf("can't reach the box at %s: %w", *host, err))
	}
	var claim struct {
		ClaimID         string      `json:"claim_id"`
		ServerPublicKey pairing.Key `json:"server_public_key"`
		BoxName         string      `json:"box_name"`
		BoxID           string      `json:"box_id"`
	}
	if resp.StatusCode != http.StatusOK {
		err := apiError(resp)
		resp.Body.Close()
		return fail(err)
	}
	err = json.NewDecoder(resp.Body).Decode(&claim)
	resp.Body.Close()
	if err != nil || claim.ServerPublicKey.IsZero() {
		return fail(errors.New("the box's answer couldn't be read"))
	}
	// The number this device shows is computed here, from the key it was given, never taken from the box: a man in
	// the middle who swapped either key makes it differ from the number on the box's screen.
	confirmation := pairing.Confirmation(claim.ServerPublicKey, public, normalized)
	emit("confirm", map[string]any{"confirmation": pairing.FormatConfirmation(confirmation), "box_name": claim.BoxName,
		"box_id": claim.BoxID, "message": "Check that TT-Studio on the box shows the same number, then approve there."})

	deadline := time.Now().Add(*wait)
	for time.Now().Before(deadline) {
		select {
		case <-ctx.Done():
			return fail(errors.New("cancelled"))
		case <-time.After(1500 * time.Millisecond):
		}
		resp, err := httpc.Get(base + "/v1/pair/lan-claim/" + claim.ClaimID)
		if err != nil {
			continue
		}
		var poll struct {
			State     string             `json:"state"`
			Provision *pairing.Provision `json:"provision"`
		}
		err = json.NewDecoder(resp.Body).Decode(&poll)
		resp.Body.Close()
		if err != nil {
			continue
		}
		switch poll.State {
		case "pending":
			continue
		case "approved":
			if poll.Provision == nil || poll.Provision.ServerPublicKey != claim.ServerPublicKey {
				return fail(errors.New("the box's key changed during pairing: refusing"))
			}
			emit("paired", map[string]any{"via": "lan", "config": poll.Provision.Config(private)})
			return 0
		case "rejected":
			return fail(errors.New("pairing was rejected on the box"))
		default:
			return fail(errors.New("the pairing code expired before it was approved"))
		}
	}
	return fail(errors.New("timed out waiting for approval on the box"))
}

// --- run the tunnel ---------------------------------------------------------------------------------------------

func readConfig(path string) (pairing.DeviceConfig, error) {
	var c pairing.DeviceConfig
	var raw []byte
	var err error
	if path == "-" {
		raw, err = io.ReadAll(io.LimitReader(os.Stdin, 64<<10))
	} else {
		raw, err = os.ReadFile(path)
	}
	if err != nil {
		return c, err
	}
	// Accept a bare config, or pair's NDJSON output (the last line carrying a `config`, i.e. the `paired` event).
	found := false
	for _, line := range bytes.Split(bytes.TrimSpace(raw), []byte("\n")) {
		var event struct {
			Config *pairing.DeviceConfig `json:"config"`
		}
		if json.Unmarshal(line, &event) == nil && event.Config != nil {
			c, found = *event.Config, true
		}
	}
	if !found {
		if err := json.Unmarshal(raw, &c); err != nil {
			return c, errors.New("the device config couldn't be read")
		}
	}
	if c.PrivateKey.IsZero() || c.ServerPublicKey.IsZero() || !c.Address.Is4() || len(c.Endpoints) == 0 {
		return c, errors.New("the device config is incomplete")
	}
	return c, nil
}

func parsePorts(spec string) ([]uint16, error) {
	var ports []uint16
	for _, part := range strings.Split(spec, ",") {
		part = strings.TrimSpace(part)
		if part == "" {
			continue
		}
		lo, hi, ranged := strings.Cut(part, "-")
		a, err := strconv.ParseUint(lo, 10, 16)
		if err != nil {
			return nil, fmt.Errorf("bad port %q", part)
		}
		b := a
		if ranged {
			if b, err = strconv.ParseUint(hi, 10, 16); err != nil || b < a {
				return nil, fmt.Errorf("bad port range %q", part)
			}
		}
		for p := a; p <= b; p++ {
			if !layout.DevicePortAllowed(uint16(p)) || p == layout.PairingPort {
				return nil, fmt.Errorf("port %d isn't reachable through the tunnel", p)
			}
			ports = append(ports, uint16(p))
		}
	}
	return ports, nil
}

func ping(c *http.Client) error {
	resp, err := c.Get(client.OriginURL(layout.Origin, layout.PairingPort, "/v1/ping"))
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return apiError(resp)
	}
	return nil
}

func cmdUp(ctx context.Context, args []string) int {
	fs := flag.NewFlagSet("up", flag.ContinueOnError)
	configPath := fs.String("config", "-", "device config file, or - for stdin")
	forward := fs.String("forward", "3000,4000,3080-3099", "loopback ports to forward through the tunnel")
	bind := fs.String("bind", "127.0.0.1", "local address for the forwards")
	if err := fs.Parse(args); err != nil {
		return 2
	}
	cfg, err := readConfig(*configPath)
	if err != nil {
		return fail(err)
	}
	ports, err := parsePorts(*forward)
	if err != nil {
		return fail(err)
	}
	var t client.Tunnel
	defer t.Stop()
	connect := func() (string, error) {
		return t.ConnectAny(ctx, client.SpecFor(cfg, ""), cfg.Endpoints, 5*time.Second, ping)
	}
	used, err := connect()
	if err != nil {
		return fail(err)
	}
	emit("connected", map[string]any{"endpoint": used, "box_name": cfg.BoxName, "box_id": cfg.BoxID})

	// Loopback listeners, same port numbers as on the box (the UI builds URLs from its own host and port).
	listening := []uint16{}
	for _, p := range ports {
		ln, err := net.Listen("tcp", net.JoinHostPort(*bind, strconv.Itoa(int(p))))
		if err != nil {
			emit("forward_failed", map[string]any{"port": p, "message": err.Error()})
			continue
		}
		listening = append(listening, p)
		go serveForward(ctx, &t, ln, p)
		go func() { <-ctx.Done(); ln.Close() }()
	}
	emit("forwarding", map[string]any{"ports": listening, "bind": *bind})

	// Health: ping every 20 s; after 3 failures, reconnect (re-choosing the endpoint: LAN first).
	failures := 0
	tick := time.NewTicker(20 * time.Second)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			emit("stopped", nil)
			return 0
		case <-tick.C:
		}
		if err := ping(t.HTTPClient(5 * time.Second)); err == nil {
			failures = 0
			continue
		} else {
			failures++
			emit("degraded", map[string]any{"failures": failures, "message": err.Error()})
		}
		if failures >= 3 {
			if used, err := connect(); err == nil {
				failures = 0
				emit("connected", map[string]any{"endpoint": used, "box_name": cfg.BoxName, "box_id": cfg.BoxID, "reconnected": true})
			} else {
				emit("disconnected", map[string]any{"message": err.Error()})
			}
		}
	}
}

func serveForward(ctx context.Context, t *client.Tunnel, ln net.Listener, port uint16) {
	for {
		local, err := ln.Accept()
		if err != nil {
			return
		}
		go func() {
			defer local.Close()
			dctx, cancel := context.WithTimeout(ctx, 10*time.Second)
			remote, err := t.Dial(dctx, port)
			cancel()
			if err != nil {
				return
			}
			defer remote.Close()
			done := make(chan struct{}, 2)
			go func() { _, _ = io.Copy(remote, local); closeWrite(remote); done <- struct{}{} }()
			go func() { _, _ = io.Copy(local, remote); closeWrite(local); done <- struct{}{} }()
			<-done
			<-done
		}()
	}
}

func closeWrite(c net.Conn) {
	if cw, ok := c.(interface{ CloseWrite() error }); ok {
		_ = cw.CloseWrite()
	}
}

func cmdUnlink(ctx context.Context, args []string) int {
	fs := flag.NewFlagSet("unlink", flag.ContinueOnError)
	configPath := fs.String("config", "-", "device config file, or - for stdin")
	if err := fs.Parse(args); err != nil {
		return 2
	}
	cfg, err := readConfig(*configPath)
	if err != nil {
		return fail(err)
	}
	var t client.Tunnel
	defer t.Stop()
	_, err = t.ConnectAny(ctx, client.SpecFor(cfg, ""), cfg.Endpoints, 5*time.Second, func(c *http.Client) error {
		resp, err := c.Post(client.OriginURL(layout.Origin, layout.PairingPort, "/v1/devices/self/unlink"), "application/json", nil)
		if err != nil {
			return err
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return apiError(resp)
		}
		return nil
	})
	if err != nil {
		return fail(err)
	}
	emit("unlinked", map[string]any{"device_id": cfg.DeviceID})
	return 0
}

func apiError(resp *http.Response) error {
	var body struct {
		Error string `json:"error"`
	}
	_ = json.NewDecoder(io.LimitReader(resp.Body, 4096)).Decode(&body)
	if body.Error == "" {
		body.Error = resp.Status
	}
	return errors.New(body.Error)
}
