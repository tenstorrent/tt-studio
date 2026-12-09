// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/grandcat/zeroconf"
)

// ServiceType is what a TT-Studio box with remote access on advertises over mDNS.
const ServiceType = "_tt-studio._tcp"

// runDiscovery is `tt-studio-remote discovery`, the service's LAN helper. It runs on the host's network (multicast
// and the box's own LAN address need it), unprivileged, and talks to the service only over the admin socket:
//
//   - it reports the box's LAN address, which the service puts first in a device's endpoints, and the host's name
//     (the default box name);
//   - while remote access is on, it advertises the box over mDNS so the desktop app's "On this network" pairing can
//     find it. The advertised port is the TT-Studio API (the UI port), where LAN pairing happens. Only public facts
//     are published: the box's name, its short id and that port.
func runDiscovery(socket string, apiPort int) {
	client := &http.Client{Timeout: 5 * time.Second, Transport: &http.Transport{
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			return (&net.Dialer{}).DialContext(ctx, "unix", socket)
		},
	}}
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, os.Interrupt, syscall.SIGTERM)

	var server *zeroconf.Server
	var advertised string // name/id/port advertised now
	shutdown := func() {
		if server != nil {
			server.Shutdown()
			server, advertised = nil, ""
			log.Printf("discovery: stopped advertising")
		}
	}
	defer shutdown()
	reported := ""
	for {
		hostname, _ := os.Hostname()
		if lan := lanAddress(); lan.IsValid() && lan.String()+hostname != reported {
			body, _ := json.Marshal(map[string]string{"address": lan.String(), "hostname": hostname})
			if resp, err := client.Post("http://tt-studio-remote/admin/host", "application/json", bytes.NewReader(body)); err == nil {
				resp.Body.Close()
				if resp.StatusCode == http.StatusOK {
					reported = lan.String() + hostname
				}
			}
		}
		var st struct {
			Running bool   `json:"running"`
			BoxName string `json:"box_name"`
			BoxID   string `json:"box_id"`
		}
		if resp, err := client.Get("http://tt-studio-remote/admin/status"); err == nil {
			_ = json.NewDecoder(resp.Body).Decode(&st)
			resp.Body.Close()
		}
		want := ""
		if st.Running && st.BoxID != "" {
			want = st.BoxName + "\x00" + st.BoxID
		}
		if want != advertised {
			shutdown()
			if want != "" {
				server = advertise(st.BoxName, st.BoxID, apiPort)
				if server != nil {
					advertised = want
					log.Printf("discovery: advertising box %s on port %d", st.BoxID, apiPort)
				}
			}
		}
		select {
		case <-stop:
			return
		case <-time.After(5 * time.Second):
		}
	}
}

func advertise(name, id string, apiPort int) *zeroconf.Server {
	ifaces := lanInterfaces()
	if len(ifaces) == 0 {
		log.Printf("discovery: no LAN interface to advertise on")
		return nil
	}
	server, err := zeroconf.Register(name, ServiceType, "local.", apiPort,
		[]string{"v=2", "id=" + id, "name=" + name, "api=" + strconv.Itoa(apiPort)}, ifaces)
	if err != nil {
		log.Printf("discovery: %v", err)
		return nil
	}
	return server
}

// lanAddress is the host's address on its default route (no packet is sent).
func lanAddress() netip.Addr {
	c, err := net.Dial("udp4", "192.0.2.1:9")
	if err != nil {
		return netip.Addr{}
	}
	defer c.Close()
	ap, err := netip.ParseAddrPort(c.LocalAddr().String())
	if err != nil || ap.Addr().IsLoopback() || !ap.Addr().IsPrivate() {
		return netip.Addr{}
	}
	return ap.Addr()
}

// lanInterfaces are the host's real network interfaces: up, multicast-capable, with a private IPv4 address, and not
// a Docker bridge, a veth, loopback or a tunnel. Advertising on Docker bridges would hand desktops addresses they
// can't reach.
func lanInterfaces() []net.Interface {
	all, err := net.Interfaces()
	if err != nil {
		return nil
	}
	var out []net.Interface
	for _, i := range all {
		if i.Flags&net.FlagUp == 0 || i.Flags&net.FlagMulticast == 0 || i.Flags&net.FlagLoopback != 0 {
			continue
		}
		if strings.HasPrefix(i.Name, "docker") || strings.HasPrefix(i.Name, "br-") || strings.HasPrefix(i.Name, "veth") ||
			strings.HasPrefix(i.Name, "tun") || strings.HasPrefix(i.Name, "wg") {
			continue
		}
		addrs, _ := i.Addrs()
		for _, a := range addrs {
			if ipnet, ok := a.(*net.IPNet); ok && ipnet.IP.To4() != nil && ipnet.IP.IsPrivate() {
				out = append(out, i)
				break
			}
		}
	}
	return out
}
