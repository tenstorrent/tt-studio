// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package main

import (
	"context"
	"flag"
	"net"
	"strconv"
	"strings"
	"time"

	"github.com/grandcat/zeroconf"
)

// ServiceType is what a TT-Studio box with remote access on advertises over mDNS.
const ServiceType = "_tt-studio._tcp"

func cmdDiscover(ctx context.Context, args []string) int {
	fs := flag.NewFlagSet("discover", flag.ContinueOnError)
	timeout := fs.Duration("timeout", 3*time.Second, "how long to listen")
	if err := fs.Parse(args); err != nil {
		return 2
	}
	resolver, err := zeroconf.NewResolver(nil)
	if err != nil {
		return fail(err)
	}
	entries := make(chan *zeroconf.ServiceEntry)
	ctx, cancel := context.WithTimeout(ctx, *timeout)
	defer cancel()
	seen := map[string]bool{}
	done := make(chan struct{})
	go func() {
		defer close(done)
		for e := range entries {
			txt := map[string]string{}
			for _, kv := range e.Text {
				if k, v, ok := strings.Cut(kv, "="); ok {
					txt[k] = v
				}
			}
			for _, ip := range e.AddrIPv4 {
				key := txt["id"] + ip.String()
				if seen[key] || ip.IsLinkLocalUnicast() {
					continue
				}
				seen[key] = true
				// The advertised port is the box's TT-Studio API (where LAN pairing happens); pass host:port to
				// pair-lan as is.
				emit("box", map[string]any{"name": txt["name"], "box_id": txt["id"], "host": ip.String(),
					"port": e.Port, "address": net.JoinHostPort(ip.String(), strconv.Itoa(e.Port)), "version": txt["v"]})
			}
		}
	}()
	if err := resolver.Browse(ctx, ServiceType, "local.", entries); err != nil {
		return fail(err)
	}
	<-ctx.Done()
	<-done
	emit("discover_done", map[string]any{"found": len(seen)})
	return 0
}
