// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httputil"
	"net/netip"
	"strconv"
	"sync"
	"time"

	"github.com/tenstorrent/tt-studio/remote-access/internal/layout"
)

// deviceGate admits a connection only from a tunnel address that belongs to a paired device right now. A device
// removed while connected keeps its open connections until they close; WireGuard drops its packets once its peer
// is removed. Bootstrap peers (pairing links) never pass: they may only use the tunnel API.
func (g *Gateway) deviceGate(remote net.Addr) (*Device, bool) {
	ap, err := netip.ParseAddrPort(remote.String())
	if err != nil || !layout.IsDevice(ap.Addr().Unmap()) {
		return nil, false
	}
	d, ok := g.store.ByAddress(ap.Addr().Unmap())
	if ok {
		g.store.Touch(d.ID, time.Now())
	}
	return d, ok
}

// Upstreams are TT-Studio's containers on tt_studio_network, reached by name, never through the host's published
// ports (traffic from a container to the host meets the host firewall).

// picker dials the first of several candidate upstreams that accepts, remembering the one that worked (the
// frontend is nginx on :80 in production and Vite on :3000 in dev mode).
type picker struct {
	candidates []string
	mu         sync.Mutex
	current    string
}

func (p *picker) DialContext(ctx context.Context, _, _ string) (net.Conn, error) {
	p.mu.Lock()
	order := append([]string{}, p.candidates...)
	if p.current != "" {
		order = append([]string{p.current}, order...)
	}
	p.mu.Unlock()
	var last error = errors.New("no upstream configured")
	for _, c := range order {
		dctx, cancel := context.WithTimeout(ctx, 3*time.Second)
		conn, err := (&net.Dialer{}).DialContext(dctx, "tcp", c)
		cancel()
		if err == nil {
			p.mu.Lock()
			p.current = c
			p.mu.Unlock()
			return conn, nil
		}
		last = err
	}
	return nil, last
}

// UIProxy relays the TT-Studio UI for paired devices. It is HTTP-aware so it can mark every request as coming
// through the tunnel: the backend refuses remote-access administration and pairing from tunnelled requests.
func (g *Gateway) UIProxy() http.Handler {
	proxy := &httputil.ReverseProxy{
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.Out.URL.Scheme, pr.Out.URL.Host = "http", "tt-studio-ui"
			pr.Out.Host = pr.In.Host // keep the browser's Host (127.0.0.1:3000 on the device): Django and Vite allow it
			pr.Out.Header.Del("X-Forwarded-For")
			pr.Out.Header.Set("X-TT-Remote", "1")
		},
		Transport:     &http.Transport{DialContext: g.ui.DialContext, MaxIdleConns: 32, IdleConnTimeout: 60 * time.Second},
		FlushInterval: -1, // stream SSE and long responses as they come
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			http.Error(w, "TT-Studio isn't answering on the box", http.StatusBadGateway)
		},
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		d, ok := g.deviceGate(addrOf(r.RemoteAddr))
		if !ok {
			http.Error(w, "not a paired device", http.StatusForbidden)
			return
		}
		r.Header.Set("X-TT-Remote-Device", d.ID)
		proxy.ServeHTTP(w, r)
	})
}

// relayTarget says where a raw TCP relay on port p of A goes now: the LiteLLM gateway, or the marketplace app that
// publishes p on the box (false when no app is running there).
func (g *Gateway) relayTarget(p uint16) func() (string, bool) {
	if p == layout.GatewayPort {
		return func() (string, bool) { return g.cfg.LiteLLMUpstream, g.cfg.LiteLLMUpstream != "" }
	}
	return func() (string, bool) { return g.apps.Lookup(int(p)) }
}

// apps maps a marketplace app's host port to its container on tt_studio_network, from the backend's marketplace
// list (fetched through the UI upstream), cached for a few seconds.
type apps struct {
	ui      *picker
	mu      sync.Mutex
	fetched time.Time
	byPort  map[int]string
}

func (a *apps) Lookup(port int) (string, bool) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if time.Since(a.fetched) > 5*time.Second {
		a.refreshLocked()
	}
	target, ok := a.byPort[port]
	return target, ok
}

func (a *apps) refreshLocked() {
	a.fetched = time.Now()
	client := &http.Client{Timeout: 5 * time.Second, Transport: &http.Transport{DialContext: a.ui.DialContext}}
	req, _ := http.NewRequest("GET", "http://tt-studio-ui/models-api/marketplace/apps/", nil)
	req.Host = "localhost"
	resp, err := client.Do(req)
	if err != nil {
		return
	}
	defer resp.Body.Close()
	var body struct {
		Apps []struct {
			Status        string `json:"status"`
			HostPort      int    `json:"host_port"`
			ContainerName string `json:"container_name"`
			ContainerPort int    `json:"container_port"`
		} `json:"apps"`
	}
	if json.NewDecoder(resp.Body).Decode(&body) != nil {
		return
	}
	byPort := map[int]string{}
	for _, app := range body.Apps {
		if app.Status == "running" && app.HostPort > 0 && app.ContainerName != "" && app.ContainerPort > 0 {
			byPort[app.HostPort] = net.JoinHostPort(app.ContainerName, strconv.Itoa(app.ContainerPort))
		}
	}
	a.byPort = byPort
}

type stringAddr string

func (a stringAddr) Network() string { return "tcp" }
func (a stringAddr) String() string  { return string(a) }
func addrOf(s string) net.Addr       { return stringAddr(s) }

// TCPRelay relays raw TCP from paired devices to whatever target() names now. It returns when the listener closes
// (remote access turned off).
func (g *Gateway) TCPRelay(ln net.Listener, target func() (string, bool)) {
	for {
		conn, err := ln.Accept()
		if err != nil {
			var ne net.Error
			if errors.As(err, &ne) && ne.Timeout() {
				time.Sleep(100 * time.Millisecond)
				continue
			}
			return
		}
		if _, ok := g.deviceGate(conn.RemoteAddr()); !ok {
			conn.Close()
			continue
		}
		go func() {
			upstream, ok := target()
			if !ok {
				conn.Close() // e.g. no marketplace app on that port
				return
			}
			relay(conn, upstream)
		}()
	}
}

func relay(client net.Conn, upstream string) {
	defer client.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	server, err := (&net.Dialer{}).DialContext(ctx, "tcp", upstream)
	cancel()
	if err != nil {
		return // nothing listening (e.g. that marketplace app isn't running)
	}
	defer server.Close()
	var wg sync.WaitGroup
	wg.Add(2)
	pipe := func(dst, src net.Conn) {
		defer wg.Done()
		_, _ = io.Copy(dst, src)
		if c, ok := dst.(interface{ CloseWrite() error }); ok {
			_ = c.CloseWrite()
		}
	}
	go pipe(server, client)
	go pipe(client, server)
	wg.Wait()
}
