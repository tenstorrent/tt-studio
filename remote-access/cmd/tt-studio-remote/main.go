// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Command tt-studio-remote is TT-Studio's remote-access service: the box's end of the WireGuard tunnels that the
// TT-Studio desktop app uses to reach this box from anywhere, plus pairing and the paired-device list.
//
// It always runs while TT-Studio runs, unprivileged, on tt_studio_network like TT-Studio's other services, with its
// WireGuard UDP port published by Docker. Remote access itself is off until the owner turns it on (Settings → Pair a
// device, or run.py): only then does anything listen on that port. Turning it off closes it and ends every tunnel;
// paired devices are kept.
//
// WireGuard terminates in a userspace TCP/IP stack holding the tunnel origin A = 10.79.0.1, so a peer can reach only
// what is listening on A: the tunnel API (9444) and relays to TT-Studio's UI (3000), LiteLLM gateway (4000) and
// marketplace apps (3080–3099). Bootstrap peers (one per pairing link) reach the tunnel API only.
//
// `tt-studio-remote discovery` is its LAN helper (host network, see discovery.go): it advertises the box over mDNS
// while remote access is on and tells the service the box's LAN address.
//
// Its management API is on a Unix socket in its state folder, reached only by the TT-Studio backend (the API every
// client uses: the web UI, run.py, the desktop apps) and the discovery helper. It logs no keys, links, codes or
// secrets. See dev-docs/remote-access.md.
package main

import (
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

// Box is what identifies this TT-Studio box to devices.
type Box struct {
	Name      string
	ID        string
	PublicKey pairing.Key
	Endpoints []string // UDP host:port, LAN first, then the public one; empty while remote access is off
}

// Config is how the service was started (environment), as opposed to Settings (the owner's choices).
type Config struct {
	StateDir        string
	Socket          string
	ListenPort      int      // WireGuard's UDP port in the container
	PublicPort      int      // the port Docker publishes it on (what devices dial)
	UIUpstreams     []string // TT-Studio's UI on tt_studio_network (nginx in production, Vite in dev mode)
	LiteLLMUpstream string   // the LiteLLM gateway on tt_studio_network
	LANAddress      string   // fixed LAN address (TT_REMOTE_LAN_ADDRESS); otherwise the discovery helper reports it
	Hostname        string   // default box name (the host's name, once the discovery helper reports it)
	FixedName       bool     // Hostname came from TT_REMOTE_BOX_NAME: keep it
}

type Gateway struct {
	cfg      Config
	private  pairing.Key
	public   pairing.Key
	store    *Store
	pairings *Pairings
	ui       *picker
	apps     *apps
	box      atomic.Pointer[Box]
	lan      atomic.Value // string: the box's LAN address as last reported

	mu       sync.Mutex // guards settings, tunnel, lastErr
	settings Settings
	tunnel   *Tunnel
	lastErr  string
}

func env(name, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(name)); v != "" {
		return v
	}
	return fallback
}

func envInt(name string, fallback int) int {
	n, err := strconv.Atoi(env(name, ""))
	if err != nil {
		return fallback
	}
	return n
}

// endpoint normalises "host" or "host:port" to "host:port".
func endpoint(value string, port int) string {
	if value == "" {
		return ""
	}
	if _, _, err := net.SplitHostPort(value); err == nil {
		return value
	}
	return net.JoinHostPort(strings.Trim(value, "[]"), strconv.Itoa(port))
}

// NewGateway opens the state in cfg.StateDir (creating the box's key on first start).
func NewGateway(cfg Config) (*Gateway, error) {
	if cfg.ListenPort == 0 {
		cfg.ListenPort = DefaultWGPort
	}
	if cfg.PublicPort == 0 {
		cfg.PublicPort = cfg.ListenPort
	}
	if err := os.MkdirAll(cfg.StateDir, 0o700); err != nil {
		return nil, err
	}
	private, err := loadKey(cfg.StateDir)
	if err != nil {
		return nil, err
	}
	public, err := pairing.PublicKey(private)
	if err != nil {
		return nil, err
	}
	// devices.json lived in gateway/ in the first layout; keep reading it there if that's where it is.
	deviceDir := cfg.StateDir
	if _, err := os.Stat(filepath.Join(cfg.StateDir, "gateway", "devices.json")); err == nil {
		deviceDir = filepath.Join(cfg.StateDir, "gateway")
	}
	store, err := OpenStore(deviceDir)
	if err != nil {
		return nil, err
	}
	settings, err := loadSettings(cfg.StateDir)
	if err != nil {
		return nil, err
	}
	ui := &picker{candidates: cfg.UIUpstreams}
	g := &Gateway{cfg: cfg, private: private, public: public, store: store, settings: settings, ui: ui, apps: &apps{ui: ui}}
	g.lan.Store(cfg.LANAddress)
	g.pairings = NewPairings(g.Box, store, g.reconcile, time.Now)
	g.publishBox()
	return g, nil
}

// Box is the box as devices see it now.
func (g *Gateway) Box() *Box { return g.box.Load() }

// LANAddress is the box's address on its LAN, "" until known.
func (g *Gateway) LANAddress() string { return g.lan.Load().(string) }

// SetHost records the box's LAN address and host name, as the discovery helper sees them on the host's network (this
// container's own are Docker's). A fixed TT_REMOTE_LAN_ADDRESS or TT_REMOTE_BOX_NAME wins.
func (g *Gateway) SetHost(a netip.Addr, hostname string) {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.cfg.LANAddress == "" && a.IsValid() {
		g.lan.Store(a.String())
	}
	if !g.cfg.FixedName && hostname != "" {
		g.cfg.Hostname = hostname
	}
	g.publishBox()
}

// publishBox recomputes the box's name and endpoints from the settings. Called with g.mu held (or before serving).
func (g *Gateway) publishBox() {
	name := g.settings.BoxName
	if name == "" {
		name = g.cfg.Hostname
	}
	box := &Box{Name: name, ID: pairing.BoxID(g.public), PublicKey: g.public}
	if g.tunnel != nil {
		if lan := g.LANAddress(); lan != "" {
			box.Endpoints = append(box.Endpoints, endpoint(lan, g.cfg.PublicPort))
		}
		if ep := endpoint(g.settings.PublicEndpoint, g.cfg.PublicPort); ep != "" {
			box.Endpoints = append(box.Endpoints, ep)
		}
	}
	g.box.Store(box)
}

// desired is the WireGuard peer set: paired devices plus open pairings' bootstrap peers.
func (g *Gateway) desired() map[pairing.Key]netip.Addr {
	want := g.store.Peers()
	for k, a := range g.pairings.BootstrapPeers() {
		want[k] = a
	}
	return want
}

// reconcile brings the tunnel's peers up to date after a device or a pairing changes.
func (g *Gateway) reconcile() {
	g.mu.Lock()
	t := g.tunnel
	g.mu.Unlock()
	if t == nil {
		return
	}
	if err := t.SetPeers(g.desired()); err != nil {
		log.Printf("tunnel: peer update failed: %v", err)
	}
}

// startLocked brings the tunnel up. g.mu is held.
func (g *Gateway) startLocked() error {
	if g.tunnel != nil {
		return nil
	}
	t, err := StartTunnel(g, g.private, g.cfg.ListenPort)
	if err != nil {
		g.lastErr = err.Error()
		return err
	}
	g.tunnel, g.lastErr = t, ""
	g.publishBox()
	if err := t.SetPeers(g.desired()); err != nil {
		log.Printf("tunnel: peer update failed: %v", err)
	}
	log.Printf("remote access on: box %s, %d endpoint(s), %d paired device(s)", g.Box().ID, len(g.Box().Endpoints), len(g.store.List()))
	return nil
}

// stopLocked ends every tunnel. g.mu is held.
func (g *Gateway) stopLocked() {
	if g.tunnel != nil {
		g.tunnel.Close()
		g.tunnel = nil
		log.Printf("remote access off")
	}
	g.publishBox()
}

// Enable turns remote access on (applying change first) and remembers that it is on.
func (g *Gateway) Enable(change SettingsChange) error {
	g.mu.Lock()
	defer g.mu.Unlock()
	next, err := change.apply(g.settings)
	if err != nil {
		return err
	}
	previous := g.settings
	g.settings = next
	if err := g.startLocked(); err != nil {
		g.settings = previous
		g.publishBox()
		return err
	}
	g.settings.Enabled = true
	g.publishBox()
	return saveSettings(g.cfg.StateDir, g.settings)
}

// Disable turns remote access off: nothing listens on the UDP port, every pairing in progress is cancelled.
func (g *Gateway) Disable() error {
	g.mu.Lock()
	g.stopLocked()
	g.settings.Enabled = false
	g.lastErr = ""
	err := saveSettings(g.cfg.StateDir, g.settings)
	g.mu.Unlock()
	g.pairings.CancelAll()
	return err
}

// Update changes settings without turning remote access on or off.
func (g *Gateway) Update(change SettingsChange) error {
	g.mu.Lock()
	defer g.mu.Unlock()
	next, err := change.apply(g.settings)
	if err != nil {
		return err
	}
	g.settings = next
	g.publishBox()
	return saveSettings(g.cfg.StateDir, g.settings)
}

// Status is the service's state for the admin API.
type Status struct {
	Enabled        bool     `json:"enabled"`
	Running        bool     `json:"running"`
	Error          string   `json:"error,omitempty"`
	BoxName        string   `json:"box_name"`
	BoxID          string   `json:"box_id"`
	Endpoints      []string `json:"endpoints"`
	LANAddress     string   `json:"lan_address"`
	PublicEndpoint string   `json:"public_endpoint"`
	WGPort         int      `json:"wg_port"`
	Devices        int      `json:"devices"`
	Online         int      `json:"online"`
}

func (g *Gateway) Status() Status {
	g.mu.Lock()
	s := Status{Enabled: g.settings.Enabled, Running: g.tunnel != nil, Error: g.lastErr,
		PublicEndpoint: g.settings.PublicEndpoint, WGPort: g.cfg.PublicPort}
	g.mu.Unlock()
	box := g.Box()
	s.BoxName, s.BoxID, s.Endpoints = box.Name, box.ID, append([]string{}, box.Endpoints...)
	s.LANAddress = g.LANAddress()
	hs := g.handshakes()
	now := time.Now()
	for _, d := range g.store.List() {
		s.Devices++
		if viewDevice(d, hs, now).Online {
			s.Online++
		}
	}
	return s
}

func (g *Gateway) handshakes() map[string]uint64 {
	g.mu.Lock()
	t := g.tunnel
	g.mu.Unlock()
	if t == nil {
		return map[string]uint64{}
	}
	return t.Handshakes()
}

// Run starts remote access if the owner left it on, and keeps retrying if it couldn't start.
func (g *Gateway) Run() {
	for {
		g.mu.Lock()
		if g.settings.Enabled && g.tunnel == nil {
			if err := g.startLocked(); err != nil {
				log.Printf("remote access: can't start yet: %v", err)
			}
		}
		g.mu.Unlock()
		time.Sleep(30 * time.Second)
	}
}

// listenSocket serves the admin API on a Unix socket. The socket lives in this service's state folder (mode 0700) on
// TT-Studio's persistent volume, which only this service, its discovery helper and the TT-Studio backend mount; that
// folder is the access boundary, so the socket itself is open to the containers' users (they differ).
func listenSocket(path string) (net.Listener, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return nil, err
	}
	_ = os.Remove(path)
	ln, err := net.Listen("unix", path)
	if err != nil {
		return nil, err
	}
	if err := os.Chmod(path, 0o666); err != nil {
		ln.Close()
		return nil, err
	}
	return ln, nil
}

func main() {
	log.SetFlags(log.LstdFlags | log.LUTC)
	socket := env("TT_REMOTE_SOCKET", "/state/admin.sock")
	if len(os.Args) > 1 && os.Args[1] == "discovery" {
		runDiscovery(socket, envInt("TT_REMOTE_API_PORT", pairing.DefaultAPIPort))
		return
	}
	hostname, fixedName := env("TT_REMOTE_BOX_NAME", ""), true
	if hostname == "" {
		hostname, _ = os.Hostname()
		fixedName = false
	}
	cfg := Config{
		StateDir:        env("TT_REMOTE_STATE", "/state"),
		Socket:          socket,
		ListenPort:      envInt("TT_REMOTE_LISTEN_PORT", DefaultWGPort),
		PublicPort:      envInt("TT_REMOTE_WG_PORT", DefaultWGPort),
		UIUpstreams:     strings.Split(env("TT_REMOTE_UI_UPSTREAMS", "tt_studio_frontend:80,tt_studio_frontend:3000"), ","),
		LiteLLMUpstream: env("TT_REMOTE_LITELLM_UPSTREAM", "tt_studio_litellm:4000"),
		LANAddress:      env("TT_REMOTE_LAN_ADDRESS", ""),
		Hostname:        hostname,
		FixedName:       fixedName,
	}
	g, err := NewGateway(cfg)
	if err != nil {
		log.Fatalf("state: %v", err)
	}
	go func() {
		for range time.Tick(5 * time.Second) {
			g.pairings.Sweep()
		}
	}()
	go func() {
		for range time.Tick(time.Minute) {
			g.store.Flush()
		}
	}()
	go g.Run()

	ln, err := listenSocket(cfg.Socket)
	if err != nil {
		log.Fatalf("admin socket: %v", err)
	}
	srv := &http.Server{Handler: g.AdminAPI(), ReadHeaderTimeout: 10 * time.Second}
	go func() { log.Fatalf("admin: %v", srv.Serve(ln)) }()
	log.Printf("tt-studio-remote: box %s, %d paired device(s), remote access %s", g.Box().ID, len(g.store.List()),
		map[bool]string{true: "on", false: "off"}[g.Status().Enabled])

	stop := make(chan os.Signal, 1)
	signal.Notify(stop, os.Interrupt, syscall.SIGTERM)
	<-stop
	g.mu.Lock()
	g.stopLocked()
	g.mu.Unlock()
	g.store.Flush()
}
