// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Package pairing holds what the gateway and the desktop sidecar must agree on: the pairing link, the short LAN
// code, the confirmation number, the box id and the device's tunnel configuration. See dev-docs/remote-access.md.
package pairing

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strconv"
	"strings"
	"time"

	"golang.org/x/crypto/curve25519"
)

// LinkScheme prefixes a pairing link.
const LinkScheme = "tt-studio-pair:"

// LinkVersion is the link format this package writes and reads.
const LinkVersion = 1

// ErrLink is a pairing link that can't be read.
var ErrLink = errors.New("not a TT-Studio pairing link")

// Key is a WireGuard key (X25519).
type Key [32]byte

func (k Key) String() string { return base64.StdEncoding.EncodeToString(k[:]) }

// IsZero reports whether the key is all zeros.
func (k Key) IsZero() bool { return k == Key{} }

// MarshalText encodes a key as standard base64, as WireGuard tools show it.
func (k Key) MarshalText() ([]byte, error) { return []byte(k.String()), nil }

// UnmarshalText reads standard base64 of exactly 32 bytes.
func (k *Key) UnmarshalText(text []byte) error {
	decoded, err := base64.StdEncoding.Strict().DecodeString(string(text))
	if err != nil || len(decoded) != len(Key{}) {
		return errors.New("a WireGuard key is the base64 of 32 bytes")
	}
	copy(k[:], decoded)
	return nil
}

// ParseKey reads a standard-base64 key.
func ParseKey(s string) (Key, error) {
	var k Key
	err := k.UnmarshalText([]byte(s))
	return k, err
}

// Keypair makes an X25519 key pair, the private key clamped as WireGuard's.
func Keypair() (private, public Key, err error) {
	if _, err = rand.Read(private[:]); err != nil {
		return
	}
	private[0] &= 248
	private[31] = (private[31] & 127) | 64
	public, err = PublicKey(private)
	return
}

// PublicKey derives the public key of a private key.
func PublicKey(private Key) (Key, error) {
	var public Key
	out, err := curve25519.X25519(private[:], curve25519.Basepoint)
	if err != nil {
		return public, err
	}
	copy(public[:], out)
	return public, nil
}

// BoxID is a short, stable id for a box: the first 8 hex digits of the SHA-256 of its WireGuard public key. It is
// shown in the UI and the desktop app so a user can tell boxes apart; it is not a security check on its own.
func BoxID(serverPublic Key) string {
	sum := sha256.Sum256(serverPublic[:])
	return hex.EncodeToString(sum[:4])
}

// Link is what a pairing link carries. It holds a secret (the bootstrap private key and the pairing secret), is
// single use and expires; it must be treated like a password and never logged.
type Link struct {
	Version   int      `json:"v"`
	BoxName   string   `json:"box"`
	BoxID     string   `json:"id"`
	Endpoints []string `json:"ep"` // "host:port" (UDP), LAN first, then the public one
	// ServerPublicKey is the box's WireGuard key: the device trusts it from the link.
	ServerPublicKey Key        `json:"spk"`
	BootstrapKey    Key        `json:"bk"`  // private key of the one-use bootstrap peer
	BootstrapAddr   netip.Addr `json:"ba"`  // its tunnel address, in the bootstrap range
	PairingID       string     `json:"pid"` // which pairing this link completes
	Secret          string     `json:"s"`   // 128-bit, hex
	Expires         int64      `json:"exp"` // unix seconds
}

// Encode writes the link as "tt-studio-pair:" and base64url (unpadded) JSON.
func (l Link) Encode() string {
	raw, _ := json.Marshal(l)
	return LinkScheme + base64.RawURLEncoding.EncodeToString(raw)
}

// ParseLink reads a link, tolerating whitespace and line breaks a copy-paste may add.
func ParseLink(s string) (Link, error) {
	var l Link
	s = strings.Join(strings.Fields(s), "")
	if !strings.HasPrefix(s, LinkScheme) {
		return l, ErrLink
	}
	raw, err := base64.RawURLEncoding.DecodeString(strings.TrimPrefix(s, LinkScheme))
	if err != nil {
		return l, ErrLink
	}
	if err := json.Unmarshal(raw, &l); err != nil {
		return l, ErrLink
	}
	if l.Version != LinkVersion {
		return l, fmt.Errorf("pairing link version %d isn't supported (this app reads version %d)", l.Version, LinkVersion)
	}
	if l.ServerPublicKey.IsZero() || l.BootstrapKey.IsZero() || !l.BootstrapAddr.Is4() || l.PairingID == "" ||
		len(l.Secret) != 32 || len(l.Endpoints) == 0 {
		return l, ErrLink
	}
	return l, nil
}

// Expired reports whether the link is past its expiry.
func (l Link) Expired(now time.Time) bool { return now.Unix() >= l.Expires }

// Crockford base32: no I, L, O or U, so a typed code is hard to get wrong.
const codeAlphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

// CodeLength is the number of characters in a short code (40 bits).
const CodeLength = 8

// NewShortCode makes a random short code, unformatted (FormatCode adds the dash).
func NewShortCode() (string, error) {
	var raw [5]byte
	if _, err := rand.Read(raw[:]); err != nil {
		return "", err
	}
	n := uint64(raw[0])<<32 | uint64(raw[1])<<24 | uint64(raw[2])<<16 | uint64(raw[3])<<8 | uint64(raw[4])
	out := make([]byte, CodeLength)
	for i := CodeLength - 1; i >= 0; i-- {
		out[i] = codeAlphabet[n&31]
		n >>= 5
	}
	return string(out), nil
}

// FormatCode shows a code as XXXX-XXXX.
func FormatCode(code string) string {
	if len(code) != CodeLength {
		return code
	}
	return code[:4] + "-" + code[4:]
}

// NormalizeCode reads a typed code: case-insensitive, dashes and spaces ignored, I/L read as 1 and O as 0. It
// returns "" for anything that isn't a code.
func NormalizeCode(typed string) string {
	var b strings.Builder
	for _, r := range strings.ToUpper(typed) {
		switch {
		case r == '-' || r == ' ':
			continue
		case r == 'I' || r == 'L':
			r = '1'
		case r == 'O':
			r = '0'
		}
		if !strings.ContainsRune(codeAlphabet, r) {
			return ""
		}
		b.WriteRune(r)
	}
	if b.Len() != CodeLength {
		return ""
	}
	return b.String()
}

// Confirmation is the 6-digit number both sides show during a LAN pairing. It binds the box's key, the device's
// key and the code, so a man in the middle who swaps either key makes the two numbers differ.
func Confirmation(serverPublic, devicePublic Key, code string) string {
	h := sha256.New()
	h.Write([]byte("tt-studio-pair-confirm-v1"))
	h.Write(serverPublic[:])
	h.Write(devicePublic[:])
	h.Write([]byte(NormalizeCode(code)))
	sum := h.Sum(nil)
	return fmt.Sprintf("%06d", binary.BigEndian.Uint32(sum[:4])%1_000_000)
}

// FormatConfirmation shows a confirmation number as "482 913".
func FormatConfirmation(n string) string {
	if len(n) != 6 {
		return n
	}
	return n[:3] + " " + n[3:]
}

// DeviceConfig is what a paired device keeps (in the OS keychain) to bring its tunnel up.
type DeviceConfig struct {
	BoxName         string     `json:"box_name"`
	BoxID           string     `json:"box_id"`
	DeviceID        string     `json:"device_id"`
	PrivateKey      Key        `json:"private_key"`
	ServerPublicKey Key        `json:"server_public_key"`
	Address         netip.Addr `json:"address"`
	Origin          netip.Addr `json:"origin"`
	Endpoints       []string   `json:"endpoints"` // UDP host:port, tried in order
	MTU             int        `json:"mtu"`
	Revision        string     `json:"revision"`
}

// Provision is the gateway's answer once a pairing completes: everything but the device's private key.
type Provision struct {
	DeviceID        string     `json:"device_id"`
	BoxName         string     `json:"box_name"`
	BoxID           string     `json:"box_id"`
	ServerPublicKey Key        `json:"server_public_key"`
	Address         netip.Addr `json:"address"`
	Origin          netip.Addr `json:"origin"`
	Endpoints       []string   `json:"endpoints"`
	MTU             int        `json:"mtu"`
	Revision        string     `json:"revision"`
}

// Revision hashes every field of a provision, so a device can tell when its configuration changed.
func (p Provision) ComputeRevision() string {
	h := sha256.New()
	fmt.Fprintf(h, "%s|%s|%s|%s|%s|%s|%d", p.DeviceID, p.ServerPublicKey, p.Address, p.Origin,
		strings.Join(p.Endpoints, ","), p.BoxName, p.MTU)
	return hex.EncodeToString(h.Sum(nil))[:16]
}

// Config combines a provision with the device's private key.
func (p Provision) Config(private Key) DeviceConfig {
	return DeviceConfig{
		BoxName: p.BoxName, BoxID: p.BoxID, DeviceID: p.DeviceID, PrivateKey: private,
		ServerPublicKey: p.ServerPublicKey, Address: p.Address, Origin: p.Origin,
		Endpoints: p.Endpoints, MTU: p.MTU, Revision: p.Revision,
	}
}

// RandomHex returns n random bytes as hex.
func RandomHex(n int) (string, error) {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return hex.EncodeToString(b), nil
}

// DefaultAPIPort is where a box serves TT-Studio (the UI and, under /remote-access-api/, the API desktops use for
// LAN pairing) unless discovery says otherwise.
const DefaultAPIPort = 3000

// LANAPIBase is the base URL of a box's remote-access API from "host" or "host:port" (a discovered or typed
// address): http://host:port/remote-access-api.
func LANAPIBase(host string) string {
	host = strings.TrimSpace(host)
	host = strings.TrimPrefix(strings.TrimPrefix(host, "http://"), "https://")
	host = strings.TrimSuffix(host, "/")
	if _, _, err := net.SplitHostPort(host); err != nil {
		host = net.JoinHostPort(strings.Trim(host, "[]"), strconv.Itoa(DefaultAPIPort))
	}
	return "http://" + host + "/remote-access-api"
}
