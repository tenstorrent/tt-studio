// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package main

import (
	"encoding/hex"
	"encoding/json"
	"errors"
	"net"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"

	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

// DefaultWGPort is WireGuard's UDP port (in the container, and published on the box unless TT_REMOTE_WG_PORT says
// otherwise in .env).
const DefaultWGPort = 27343

// Settings are the owner's remote-access choices, kept in settings.json beside the devices. They change through the
// admin API only (TT-Studio Settings → Pair a device, or run.py, both through the backend).
type Settings struct {
	Enabled        bool   `json:"enabled"`
	PublicEndpoint string `json:"public_endpoint"` // DDNS name or public IP, optionally :port; "" = this network only
	BoxName        string `json:"box_name"`        // "" = the host name
}

// SettingsChange is a partial update: nil fields stay as they are.
type SettingsChange struct {
	PublicEndpoint *string `json:"public_endpoint"`
	BoxName        *string `json:"box_name"`
}

var (
	errBadEndpoint = errors.New("the public address is a host name or IP address, optionally with :port")
	errBadBoxName  = errors.New("the box name is 1 to 64 characters")
	hostnameRE     = regexp.MustCompile(`^[A-Za-z0-9]([A-Za-z0-9-]{0,62}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}[A-Za-z0-9])?)*\.?$`)
)

// validEndpoint accepts "", a host name, an IPv4/IPv6 address, or either with a port.
func validEndpoint(s string) bool {
	if s == "" {
		return true
	}
	if len(s) > 260 {
		return false
	}
	host := s
	if h, port, err := net.SplitHostPort(s); err == nil {
		n, err := strconv.Atoi(port)
		if err != nil || n < 1 || n > 65535 {
			return false
		}
		host = h
	}
	if net.ParseIP(strings.Trim(host, "[]")) != nil {
		return true
	}
	return len(host) <= 253 && hostnameRE.MatchString(host)
}

func (c SettingsChange) apply(s Settings) (Settings, error) {
	if c.PublicEndpoint != nil {
		v := strings.TrimSpace(*c.PublicEndpoint)
		if !validEndpoint(v) {
			return s, errBadEndpoint
		}
		s.PublicEndpoint = v
	}
	if c.BoxName != nil {
		v := strings.TrimSpace(*c.BoxName)
		if len(v) > 64 {
			return s, errBadBoxName
		}
		s.BoxName = v
	}
	return s, nil
}

func loadSettings(dir string) (Settings, error) {
	var s Settings
	raw, err := os.ReadFile(filepath.Join(dir, "settings.json"))
	if errors.Is(err, os.ErrNotExist) {
		return s, nil
	}
	if err != nil {
		return s, err
	}
	return s, json.Unmarshal(raw, &s)
}

func saveSettings(dir string, s Settings) error {
	raw, _ := json.MarshalIndent(s, "", "  ")
	tmp := filepath.Join(dir, "settings.json.tmp")
	if err := os.WriteFile(tmp, raw, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, filepath.Join(dir, "settings.json"))
}

// loadKey returns the box's WireGuard private key, creating it (clamped) on first start. server.key keeps the hex
// form earlier versions wrote, so a box keeps its identity (and its paired devices) across upgrades.
func loadKey(dir string) (pairing.Key, error) {
	var key pairing.Key
	path := filepath.Join(dir, "server.key")
	raw, err := os.ReadFile(path)
	switch {
	case err == nil:
		decoded, err := hex.DecodeString(strings.TrimSpace(string(raw)))
		if err != nil || len(decoded) != 32 {
			return key, errors.New("server.key is unreadable")
		}
		copy(key[:], decoded)
		return key, nil
	case errors.Is(err, os.ErrNotExist):
		private, _, err := pairing.Keypair()
		if err != nil {
			return key, err
		}
		if err := os.WriteFile(path, []byte(hex.EncodeToString(private[:])), 0o600); err != nil {
			return key, err
		}
		return private, nil
	default:
		return key, err
	}
}
