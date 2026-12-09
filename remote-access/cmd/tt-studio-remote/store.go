// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package main

import (
	"encoding/json"
	"errors"
	"net/netip"
	"os"
	"path/filepath"
	"sort"
	"sync"
	"time"

	"github.com/tenstorrent/tt-studio/remote-access/internal/layout"
	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

// Device is a paired device. Its WireGuard key is its identity: traffic from its tunnel address is traffic from it.
type Device struct {
	ID        string      `json:"id"`
	Name      string      `json:"name"`
	OS        string      `json:"os"`
	PublicKey pairing.Key `json:"public_key"`
	Address   netip.Addr  `json:"address"`
	PairedVia string      `json:"paired_via"` // "link" | "lan"
	CreatedAt int64       `json:"created_at"`
	LastSeen  int64       `json:"last_seen"`
}

var (
	errFull     = errors.New("no free tunnel address (253 devices)")
	errKeyInUse = errors.New("that key already belongs to a paired device")
	errNoDevice = errors.New("no such device")
)

// Store keeps the paired devices in devices.json (mode 0600, atomic writes).
type Store struct {
	path string

	mu      sync.Mutex
	devices map[string]*Device
	dirty   bool
}

func OpenStore(dir string) (*Store, error) {
	s := &Store{path: filepath.Join(dir, "devices.json"), devices: map[string]*Device{}}
	raw, err := os.ReadFile(s.path)
	switch {
	case errors.Is(err, os.ErrNotExist):
		return s, nil
	case err != nil:
		return nil, err
	}
	var list []*Device
	if err := json.Unmarshal(raw, &list); err != nil {
		return nil, err
	}
	for _, d := range list {
		s.devices[d.ID] = d
	}
	return s, nil
}

func (s *Store) saveLocked() error {
	list := make([]*Device, 0, len(s.devices))
	for _, d := range s.devices {
		list = append(list, d)
	}
	sort.Slice(list, func(i, j int) bool { return list[i].Address.Less(list[j].Address) })
	raw, _ := json.MarshalIndent(list, "", "  ")
	tmp := s.path + ".tmp"
	if err := os.WriteFile(tmp, raw, 0o600); err != nil {
		return err
	}
	s.dirty = false
	return os.Rename(tmp, s.path)
}

// Add registers a device on the next free device address.
func (s *Store) Add(name, osName string, key pairing.Key, via string, now time.Time) (*Device, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	used := map[netip.Addr]bool{}
	for _, d := range s.devices {
		if d.PublicKey == key {
			return nil, errKeyInUse
		}
		used[d.Address] = true
	}
	var address netip.Addr
	for n := layout.DeviceFirst; n <= layout.DeviceLast; n++ {
		a := netip.AddrFrom4([4]byte{10, 79, 0, byte(n)})
		if !used[a] {
			address = a
			break
		}
	}
	if !address.IsValid() {
		return nil, errFull
	}
	id, err := pairing.RandomHex(8)
	if err != nil {
		return nil, err
	}
	d := &Device{ID: id, Name: name, OS: osName, PublicKey: key, Address: address, PairedVia: via,
		CreatedAt: now.Unix(), LastSeen: now.Unix()}
	s.devices[id] = d
	return d, s.saveLocked()
}

func (s *Store) Remove(id string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if _, ok := s.devices[id]; !ok {
		return errNoDevice
	}
	delete(s.devices, id)
	return s.saveLocked()
}

func (s *Store) Rename(id, name string) (*Device, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	d, ok := s.devices[id]
	if !ok {
		return nil, errNoDevice
	}
	d.Name = name
	copied := *d
	return &copied, s.saveLocked()
}

// ByAddress finds the device behind a tunnel source address.
func (s *Store) ByAddress(a netip.Addr) (*Device, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, d := range s.devices {
		if d.Address == a {
			copied := *d
			return &copied, true
		}
	}
	return nil, false
}

// Touch records traffic from a device; written to disk at most once a minute by Flush.
func (s *Store) Touch(id string, now time.Time) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if d, ok := s.devices[id]; ok && now.Unix()-d.LastSeen >= 10 {
		d.LastSeen = now.Unix()
		s.dirty = true
	}
}

func (s *Store) Flush() {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.dirty {
		_ = s.saveLocked()
	}
}

func (s *Store) List() []Device {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := make([]Device, 0, len(s.devices))
	for _, d := range s.devices {
		out = append(out, *d)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].CreatedAt < out[j].CreatedAt })
	return out
}

// Peers is the devices' part of the desired WireGuard peer set.
func (s *Store) Peers() map[pairing.Key]netip.Addr {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := map[pairing.Key]netip.Addr{}
	for _, d := range s.devices {
		out[d.PublicKey] = d.Address
	}
	return out
}
