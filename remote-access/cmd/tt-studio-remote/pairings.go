// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package main

import (
	"crypto/subtle"
	"errors"
	"net/netip"
	"sort"
	"sync"
	"time"

	"github.com/tenstorrent/tt-studio/remote-access/internal/layout"
	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

const (
	pairingTTL      = 10 * time.Minute // a code or link is good for this long
	claimTTL        = 5 * time.Minute  // a LAN claim waits this long for the owner's approval
	maxOpenPairings = 5
	claimsPerMinute = 10               // LAN claims, across all clients
	bootstrapGrace  = 30 * time.Second // a used link's bootstrap peer stays this long, so its answer gets back
	nameMax         = 64
)

// Pairing states.
const (
	stateOpen      = "open"      // code and link usable
	stateClaimed   = "claimed"   // a LAN claim waits for approval
	stateCompleted = "completed" // a device was paired from it
	stateRejected  = "rejected"  // the owner rejected the LAN claim
	stateExpired   = "expired"
	stateCancelled = "cancelled"
)

var (
	errPairingGone   = errors.New("this pairing code has expired or was already used")
	errBadSecret     = errors.New("pairing refused")
	errWrongSource   = errors.New("pairing refused")
	errTooMany       = errors.New("too many open pairing codes; wait for one to expire or cancel one")
	errRateLimited   = errors.New("too many attempts; wait a minute")
	errNoClaim       = errors.New("no such claim")
	errNotClaimed    = errors.New("this pairing has no claim waiting for approval")
	errBadName       = errors.New("a device name is 1 to 64 characters")
	errBadKey        = errors.New("a device key is required")
	errBootstrapFull = errors.New("no free bootstrap address")
	errOff           = errors.New("remote access is off on this box; turn it on in Settings → Pair a device")
)

// LANClaim is a device that typed the short code and waits for the owner.
type LANClaim struct {
	ID           string
	PublicKey    pairing.Key
	Name, OS     string
	Confirmation string
	At           time.Time
}

// Pairing is one generated code/link. Its bootstrap peer exists while it is open.
type Pairing struct {
	ID        string
	Code      string // normalized short code
	Secret    string // the link's 128-bit secret, hex
	CreatedAt time.Time
	ExpiresAt time.Time
	State     string
	BootKey   pairing.Key // private
	BootPub   pairing.Key
	BootAddr  netip.Addr
	Claim     *LANClaim
	Device    *Device // set once completed
	Provision *pairing.Provision
	DoneAt    time.Time // when a link pairing completed (its bootstrap peer lingers for bootstrapGrace)
	bootGone  bool      // the lingering bootstrap peer has been dropped
}

// Pairings is the gateway's in-memory pairing state. Nothing here survives a restart, on purpose: a restart
// invalidates every outstanding code and link.
type Pairings struct {
	box     func() *Box // the box as it is now (name and endpoints can change while remote access is on)
	store   *Store
	changed func() // ask for a peer reconcile
	now     func() time.Time

	mu       sync.Mutex
	pairings map[string]*Pairing
	claims   []time.Time // LAN claim attempts in the last minute
}

func NewPairings(box func() *Box, store *Store, changed func(), now func() time.Time) *Pairings {
	return &Pairings{box: box, store: store, changed: changed, now: now, pairings: map[string]*Pairing{}}
}

func (p *Pairings) expireLocked(now time.Time) bool {
	changed := false
	for _, x := range p.pairings {
		switch {
		case (x.State == stateOpen) && !now.Before(x.ExpiresAt):
			x.State, changed = stateExpired, true
		case x.State == stateClaimed && x.Claim != nil && !now.Before(x.Claim.At.Add(claimTTL)):
			x.State, changed = stateExpired, true
		case x.State == stateCompleted && !x.DoneAt.IsZero() && !x.bootGone && !now.Before(x.DoneAt.Add(bootstrapGrace)):
			x.bootGone, changed = true, true
		}
		// Forget finished pairings after an hour; the owner's page only polls the current one.
		if x.State != stateOpen && x.State != stateClaimed && now.Sub(x.CreatedAt) > time.Hour {
			delete(p.pairings, x.ID)
		}
	}
	return changed
}

// Sweep expires pairings; run it every few seconds.
func (p *Pairings) Sweep() {
	p.mu.Lock()
	changed := p.expireLocked(p.now())
	p.mu.Unlock()
	if changed {
		p.changed()
	}
}

// Create makes a new pairing with a short code, a link secret and a bootstrap peer.
func (p *Pairings) Create() (*Pairing, string, error) {
	box := p.box()
	if len(box.Endpoints) == 0 {
		return nil, "", errOff
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	now := p.now()
	p.expireLocked(now)
	open := 0
	usedBoot := map[netip.Addr]bool{}
	for _, x := range p.pairings {
		if x.State == stateOpen || x.State == stateClaimed {
			open++
			usedBoot[x.BootAddr] = true
		}
	}
	if open >= maxOpenPairings {
		return nil, "", errTooMany
	}
	var boot netip.Addr
	for n := layout.BootstrapFirst; n <= layout.BootstrapLast; n++ {
		a := netip.AddrFrom4([4]byte{10, 79, 0, byte(n)})
		if !usedBoot[a] {
			boot = a
			break
		}
	}
	if !boot.IsValid() {
		return nil, "", errBootstrapFull
	}
	id, err := pairing.RandomHex(8)
	if err != nil {
		return nil, "", err
	}
	secret, err := pairing.RandomHex(16)
	if err != nil {
		return nil, "", err
	}
	code, err := pairing.NewShortCode()
	if err != nil {
		return nil, "", err
	}
	bootKey, bootPub, err := pairing.Keypair()
	if err != nil {
		return nil, "", err
	}
	x := &Pairing{ID: id, Code: code, Secret: secret, CreatedAt: now, ExpiresAt: now.Add(pairingTTL),
		State: stateOpen, BootKey: bootKey, BootPub: bootPub, BootAddr: boot}
	p.pairings[id] = x
	link := pairing.Link{
		Version: pairing.LinkVersion, BoxName: box.Name, BoxID: box.ID, Endpoints: box.Endpoints,
		ServerPublicKey: box.PublicKey, BootstrapKey: bootKey, BootstrapAddr: boot, PairingID: id,
		Secret: secret, Expires: x.ExpiresAt.Unix(),
	}
	go p.changed()
	return x, link.Encode(), nil
}

func (p *Pairings) Get(id string) (Pairing, bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.expireLocked(p.now())
	x, ok := p.pairings[id]
	if !ok {
		return Pairing{}, false
	}
	return *x, true
}

func (p *Pairings) Cancel(id string) bool {
	p.mu.Lock()
	x, ok := p.pairings[id]
	if ok && (x.State == stateOpen || x.State == stateClaimed) {
		x.State = stateCancelled
	}
	p.mu.Unlock()
	if ok {
		p.changed()
	}
	return ok
}

// BootstrapPeers is the open pairings' part of the desired WireGuard peer set.
func (p *Pairings) BootstrapPeers() map[pairing.Key]netip.Addr {
	p.mu.Lock()
	defer p.mu.Unlock()
	now := p.now()
	out := map[pairing.Key]netip.Addr{}
	for _, x := range p.pairings {
		open := x.State == stateOpen && now.Before(x.ExpiresAt)
		lingering := x.State == stateCompleted && !x.DoneAt.IsZero() && now.Before(x.DoneAt.Add(bootstrapGrace))
		if open || lingering {
			out[x.BootPub] = x.BootAddr
		}
	}
	return out
}

// CancelAll ends every open or claimed pairing (remote access was turned off).
func (p *Pairings) CancelAll() {
	p.mu.Lock()
	for _, x := range p.pairings {
		if x.State == stateOpen || x.State == stateClaimed {
			x.State = stateCancelled
		}
	}
	p.mu.Unlock()
	p.changed()
}

func validName(name string) bool { return len(name) >= 1 && len(name) <= nameMax }

func (p *Pairings) provision(d *Device) *pairing.Provision {
	box := p.box()
	prov := &pairing.Provision{
		DeviceID: d.ID, BoxName: box.Name, BoxID: box.ID, ServerPublicKey: box.PublicKey,
		Address: d.Address, Origin: layout.Origin, Endpoints: box.Endpoints, MTU: layout.MTU,
	}
	prov.Revision = prov.ComputeRevision()
	return prov
}

// CompleteLink finishes a link pairing. It is called over the tunnel by the link's bootstrap peer.
func (p *Pairings) CompleteLink(source netip.Addr, id, secret string, key pairing.Key, name, osName string) (*pairing.Provision, error) {
	if !validName(name) {
		return nil, errBadName
	}
	if key.IsZero() {
		return nil, errBadKey
	}
	p.mu.Lock()
	now := p.now()
	p.expireLocked(now)
	x, ok := p.pairings[id]
	if !ok || x.State != stateOpen {
		p.mu.Unlock()
		return nil, errPairingGone
	}
	if source != x.BootAddr {
		p.mu.Unlock()
		return nil, errWrongSource
	}
	if subtle.ConstantTimeCompare([]byte(secret), []byte(x.Secret)) != 1 {
		p.mu.Unlock()
		return nil, errBadSecret
	}
	if key == x.BootPub {
		p.mu.Unlock()
		return nil, errBadKey // the device must bring its own key, not keep the shared bootstrap one
	}
	d, err := p.store.Add(name, osName, key, "link", now)
	if err != nil {
		p.mu.Unlock()
		return nil, err
	}
	x.State, x.Device, x.DoneAt = stateCompleted, d, now
	x.Provision = p.provision(d)
	prov := x.Provision
	p.mu.Unlock()
	p.changed()
	return prov, nil
}

func (p *Pairings) rateLimitedLocked(now time.Time) bool {
	kept := p.claims[:0]
	for _, t := range p.claims {
		if now.Sub(t) < time.Minute {
			kept = append(kept, t)
		}
	}
	p.claims = append(kept, now)
	return len(p.claims) > claimsPerMinute
}

// ClaimLAN records a device that typed the short code on the LAN. The owner approves it in Settings after
// checking that the confirmation number matches the one the device shows.
func (p *Pairings) ClaimLAN(code string, key pairing.Key, name, osName string) (*LANClaim, error) {
	if !validName(name) {
		return nil, errBadName
	}
	box := p.box()
	if len(box.Endpoints) == 0 {
		return nil, errOff
	}
	if key.IsZero() || key == box.PublicKey {
		return nil, errBadKey
	}
	normalized := pairing.NormalizeCode(code)
	p.mu.Lock()
	defer p.mu.Unlock()
	now := p.now()
	if p.rateLimitedLocked(now) {
		return nil, errRateLimited
	}
	p.expireLocked(now)
	var match *Pairing
	for _, x := range p.pairings {
		// Compare every open code in constant time; no early exit on a match.
		if subtle.ConstantTimeCompare([]byte(normalized), []byte(x.Code)) == 1 && x.State == stateOpen {
			match = x
		}
	}
	if normalized == "" || match == nil {
		return nil, errPairingGone
	}
	claimID, err := pairing.RandomHex(16)
	if err != nil {
		return nil, err
	}
	match.Claim = &LANClaim{ID: claimID, PublicKey: key, Name: name, OS: osName,
		Confirmation: pairing.Confirmation(box.PublicKey, key, normalized), At: now}
	match.State = stateClaimed
	go p.changed() // the bootstrap peer goes: the link is spent
	claim := *match.Claim
	return &claim, nil
}

// Decide approves or rejects the LAN claim waiting on a pairing.
func (p *Pairings) Decide(id string, approve bool) (*Pairing, error) {
	p.mu.Lock()
	now := p.now()
	p.expireLocked(now)
	x, ok := p.pairings[id]
	if !ok || x.State != stateClaimed || x.Claim == nil {
		p.mu.Unlock()
		return nil, errNotClaimed
	}
	if !approve {
		x.State = stateRejected
		copied := *x
		p.mu.Unlock()
		return &copied, nil
	}
	d, err := p.store.Add(x.Claim.Name, x.Claim.OS, x.Claim.PublicKey, "lan", now)
	if err != nil {
		p.mu.Unlock()
		return nil, err
	}
	x.State, x.Device = stateCompleted, d
	x.Provision = p.provision(d)
	copied := *x
	p.mu.Unlock()
	p.changed()
	return &copied, nil
}

// PollClaim is what the device polls after a LAN claim: pending, rejected, expired, or approved with its provision.
func (p *Pairings) PollClaim(claimID string) (state string, prov *pairing.Provision, err error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.expireLocked(p.now())
	for _, x := range p.pairings {
		if x.Claim == nil || subtle.ConstantTimeCompare([]byte(x.Claim.ID), []byte(claimID)) != 1 {
			continue
		}
		switch x.State {
		case stateClaimed:
			return "pending", nil, nil
		case stateCompleted:
			return "approved", x.Provision, nil
		case stateRejected, stateCancelled:
			return "rejected", nil, nil
		default:
			return "expired", nil, nil
		}
	}
	return "", nil, errNoClaim
}

// Recent lists pairings for the admin API, newest first.
func (p *Pairings) Recent() []Pairing {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.expireLocked(p.now())
	out := make([]Pairing, 0, len(p.pairings))
	for _, x := range p.pairings {
		out = append(out, *x)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].CreatedAt.After(out[j].CreatedAt) })
	return out
}
