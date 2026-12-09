// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

package main

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/netip"
	"strings"
	"time"

	"github.com/tenstorrent/tt-studio/remote-access/internal/layout"
	"github.com/tenstorrent/tt-studio/remote-access/internal/pairing"
)

const maxBody = 16 << 10

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func writeError(w http.ResponseWriter, status int, err error) {
	writeJSON(w, status, map[string]string{"error": err.Error()})
}

func readJSON(r *http.Request, v any) error {
	decoder := json.NewDecoder(http.MaxBytesReader(nil, r.Body, maxBody))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(v); err != nil {
		return errors.New("bad request body")
	}
	return nil
}

func sourceAddr(r *http.Request) netip.Addr {
	ap, err := netip.ParseAddrPort(r.RemoteAddr)
	if err != nil {
		return netip.Addr{}
	}
	return ap.Addr().Unmap()
}

// --- tunnel API (A:9444): reached only through WireGuard ------------------------------------------------------

type completeRequest struct {
	PairingID  string      `json:"pairing_id"`
	Secret     string      `json:"secret"`
	PublicKey  pairing.Key `json:"public_key"`
	DeviceName string      `json:"device_name"`
	OS         string      `json:"os"`
}

// TunnelAPI serves bootstrap peers (pair/complete) and paired devices (ping, unlink). The caller is whoever owns
// the WireGuard key behind the source address.
func (g *Gateway) TunnelAPI() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /v1/pair/complete", func(w http.ResponseWriter, r *http.Request) {
		source := sourceAddr(r)
		if !layout.IsBootstrap(source) {
			writeError(w, http.StatusForbidden, errWrongSource)
			return
		}
		var req completeRequest
		if err := readJSON(r, &req); err != nil {
			writeError(w, http.StatusBadRequest, err)
			return
		}
		prov, err := g.pairings.CompleteLink(source, req.PairingID, req.Secret, req.PublicKey, req.DeviceName, req.OS)
		switch {
		case errors.Is(err, errBadName), errors.Is(err, errBadKey):
			writeError(w, http.StatusBadRequest, err)
		case errors.Is(err, errKeyInUse), errors.Is(err, errFull):
			writeError(w, http.StatusConflict, err)
		case err != nil:
			writeError(w, http.StatusForbidden, errPairingGone) // never say which check failed
		default:
			writeJSON(w, http.StatusOK, prov)
		}
	})
	mux.HandleFunc("GET /v1/ping", func(w http.ResponseWriter, r *http.Request) {
		d, ok := g.store.ByAddress(sourceAddr(r))
		if !ok {
			writeError(w, http.StatusForbidden, errNoDevice)
			return
		}
		g.store.Touch(d.ID, time.Now())
		box := g.Box()
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "box_id": box.ID, "box_name": box.Name, "device_id": d.ID})
	})
	mux.HandleFunc("POST /v1/devices/self/unlink", func(w http.ResponseWriter, r *http.Request) {
		d, ok := g.store.ByAddress(sourceAddr(r))
		if !ok {
			writeError(w, http.StatusForbidden, errNoDevice)
			return
		}
		_ = g.store.Remove(d.ID)
		go g.reconcile()
		writeJSON(w, http.StatusOK, map[string]any{"unlinked": d.ID})
	})
	return mux
}

// --- the admin socket: the TT-Studio backend only -----------------------------------------------------------------
//
// Everything below is served on the Unix socket that only the backend can reach. The backend is the API every client
// uses; it refuses requests that came through the tunnel (X-TT-Remote) for everything here, and passes the caller's
// address in X-TT-Client-IP for LAN pairing.

// lanSource reports whether a caller may use LAN pairing: a private or loopback address that isn't a tunnel address.
func lanSource(a netip.Addr) bool {
	a = a.Unmap()
	return a.IsValid() && (a.IsPrivate() || a.IsLoopback()) && !layout.Subnet.Contains(a)
}

func clientIP(r *http.Request) netip.Addr {
	a, err := netip.ParseAddr(strings.TrimSpace(r.Header.Get("X-TT-Client-IP")))
	if err != nil {
		return netip.Addr{}
	}
	return a
}

type lanClaimRequest struct {
	Code       string      `json:"code"`
	PublicKey  pairing.Key `json:"public_key"`
	DeviceName string      `json:"device_name"`
	OS         string      `json:"os"`
}

type pairingView struct {
	ID        string `json:"id"`
	State     string `json:"state"`
	Code      string `json:"code,omitempty"`
	CreatedAt int64  `json:"created_at"`
	ExpiresAt int64  `json:"expires_at"`
	Claim     *struct {
		DeviceName   string `json:"device_name"`
		OS           string `json:"os"`
		Confirmation string `json:"confirmation"`
		At           int64  `json:"at"`
	} `json:"claim"`
	Device *deviceView `json:"device"`
}

type deviceView struct {
	ID        string `json:"id"`
	Name      string `json:"name"`
	OS        string `json:"os"`
	Address   string `json:"address"`
	PairedVia string `json:"paired_via"`
	CreatedAt int64  `json:"created_at"`
	LastSeen  int64  `json:"last_seen"`
	Online    bool   `json:"online"`
}

func viewDevice(d Device, handshake map[string]uint64, now time.Time) *deviceView {
	last := d.LastSeen
	if h := int64(handshake[d.PublicKey.String()]); h > last {
		last = h
	}
	return &deviceView{ID: d.ID, Name: d.Name, OS: d.OS, Address: d.Address.String(), PairedVia: d.PairedVia,
		CreatedAt: d.CreatedAt, LastSeen: last, Online: last > 0 && now.Unix()-last < 180}
}

func viewPairing(x Pairing, withCode bool) pairingView {
	v := pairingView{ID: x.ID, State: x.State, CreatedAt: x.CreatedAt.Unix(), ExpiresAt: x.ExpiresAt.Unix()}
	if withCode && x.State == stateOpen {
		v.Code = pairing.FormatCode(x.Code)
	}
	if x.Claim != nil {
		v.Claim = &struct {
			DeviceName   string `json:"device_name"`
			OS           string `json:"os"`
			Confirmation string `json:"confirmation"`
			At           int64  `json:"at"`
		}{x.Claim.Name, x.Claim.OS, pairing.FormatConfirmation(x.Claim.Confirmation), x.Claim.At.Unix()}
	}
	if x.Device != nil {
		v.Device = viewDevice(*x.Device, nil, time.Now())
	}
	return v
}

func settingsError(w http.ResponseWriter, err error) {
	switch {
	case errors.Is(err, errBadEndpoint), errors.Is(err, errBadBoxName):
		writeError(w, http.StatusBadRequest, err)
	case errors.Is(err, errPortInUse):
		writeError(w, http.StatusConflict, err)
	default:
		writeError(w, http.StatusInternalServerError, err)
	}
}

// AdminAPI is the service's whole management surface (served on the Unix socket).
func (g *Gateway) AdminAPI() http.Handler {
	mux := http.NewServeMux()

	// Remote access on/off and settings.
	mux.HandleFunc("GET /admin/status", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, http.StatusOK, g.Status())
	})
	mux.HandleFunc("POST /admin/enable", func(w http.ResponseWriter, r *http.Request) {
		var change SettingsChange
		if r.ContentLength != 0 {
			if err := readJSON(r, &change); err != nil {
				writeError(w, http.StatusBadRequest, err)
				return
			}
		}
		if err := g.Enable(change); err != nil {
			settingsError(w, err)
			return
		}
		writeJSON(w, http.StatusOK, g.Status())
	})
	mux.HandleFunc("POST /admin/disable", func(w http.ResponseWriter, r *http.Request) {
		if err := g.Disable(); err != nil {
			writeError(w, http.StatusInternalServerError, err)
			return
		}
		writeJSON(w, http.StatusOK, g.Status())
	})
	mux.HandleFunc("PATCH /admin/settings", func(w http.ResponseWriter, r *http.Request) {
		var change SettingsChange
		if err := readJSON(r, &change); err != nil {
			writeError(w, http.StatusBadRequest, err)
			return
		}
		if err := g.Update(change); err != nil {
			settingsError(w, err)
			return
		}
		writeJSON(w, http.StatusOK, g.Status())
	})

	// The discovery helper (host network) reports the box's LAN address and host name.
	mux.HandleFunc("POST /admin/host", func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			Address  string `json:"address"`
			Hostname string `json:"hostname"`
		}
		if err := readJSON(r, &req); err != nil {
			writeError(w, http.StatusBadRequest, err)
			return
		}
		a, err := netip.ParseAddr(req.Address)
		if err != nil || !a.Is4() || !a.IsPrivate() {
			writeError(w, http.StatusBadRequest, errors.New("a LAN address is a private IPv4 address"))
			return
		}
		if len(req.Hostname) > 64 {
			writeError(w, http.StatusBadRequest, errBadBoxName)
			return
		}
		g.SetHost(a, req.Hostname)
		writeJSON(w, http.StatusOK, map[string]any{"lan_address": g.LANAddress(), "box_name": g.Box().Name})
	})

	// Pairing codes and links, created and decided by the owner.
	mux.HandleFunc("POST /admin/pairings", func(w http.ResponseWriter, r *http.Request) {
		x, link, err := g.pairings.Create()
		switch {
		case errors.Is(err, errOff):
			writeError(w, http.StatusConflict, err)
			return
		case errors.Is(err, errTooMany):
			writeError(w, http.StatusTooManyRequests, err)
			return
		case err != nil:
			writeError(w, http.StatusInternalServerError, err)
			return
		}
		writeJSON(w, http.StatusCreated, map[string]any{"pairing": viewPairing(*x, true), "link": link})
	})
	mux.HandleFunc("GET /admin/pairings", func(w http.ResponseWriter, r *http.Request) {
		out := []pairingView{}
		for _, x := range g.pairings.Recent() {
			out = append(out, viewPairing(x, false))
		}
		writeJSON(w, http.StatusOK, map[string]any{"pairings": out})
	})
	mux.HandleFunc("GET /admin/pairings/{id}", func(w http.ResponseWriter, r *http.Request) {
		x, ok := g.pairings.Get(r.PathValue("id"))
		if !ok {
			writeError(w, http.StatusNotFound, errPairingGone)
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"pairing": viewPairing(x, true)})
	})
	decide := func(approve bool) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			x, err := g.pairings.Decide(r.PathValue("id"), approve)
			if err != nil {
				writeError(w, http.StatusConflict, err)
				return
			}
			writeJSON(w, http.StatusOK, map[string]any{"pairing": viewPairing(*x, false)})
		}
	}
	mux.HandleFunc("POST /admin/pairings/{id}/approve", decide(true))
	mux.HandleFunc("POST /admin/pairings/{id}/reject", decide(false))
	mux.HandleFunc("DELETE /admin/pairings/{id}", func(w http.ResponseWriter, r *http.Request) {
		if !g.pairings.Cancel(r.PathValue("id")) {
			writeError(w, http.StatusNotFound, errPairingGone)
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"cancelled": r.PathValue("id")})
	})

	// Paired devices.
	mux.HandleFunc("GET /admin/devices", func(w http.ResponseWriter, r *http.Request) {
		hs := g.handshakes()
		now := time.Now()
		out := []*deviceView{}
		for _, d := range g.store.List() {
			out = append(out, viewDevice(d, hs, now))
		}
		writeJSON(w, http.StatusOK, map[string]any{"devices": out})
	})
	mux.HandleFunc("PATCH /admin/devices/{id}", func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			Name string `json:"name"`
		}
		if err := readJSON(r, &req); err != nil || !validName(req.Name) {
			writeError(w, http.StatusBadRequest, errBadName)
			return
		}
		d, err := g.store.Rename(r.PathValue("id"), req.Name)
		if err != nil {
			writeError(w, http.StatusNotFound, err)
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"device": viewDevice(*d, nil, time.Now())})
	})
	mux.HandleFunc("DELETE /admin/devices/{id}", func(w http.ResponseWriter, r *http.Request) {
		if err := g.store.Remove(r.PathValue("id")); err != nil {
			writeError(w, http.StatusNotFound, err)
			return
		}
		go g.reconcile()
		writeJSON(w, http.StatusOK, map[string]any{"removed": r.PathValue("id")})
	})

	// LAN pairing, for a desktop app on the box's network (through the backend's API, never the tunnel).
	lan := func(h http.HandlerFunc) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			if !lanSource(clientIP(r)) {
				writeError(w, http.StatusForbidden, errors.New("pairing with a code is only available on the box's local network"))
				return
			}
			h(w, r)
		}
	}
	mux.HandleFunc("GET /v1/box", lan(func(w http.ResponseWriter, r *http.Request) {
		box := g.Box()
		writeJSON(w, http.StatusOK, map[string]any{"box_name": box.Name, "box_id": box.ID, "version": pairing.LinkVersion,
			"remote_access": len(box.Endpoints) > 0})
	}))
	mux.HandleFunc("POST /v1/pair/lan-claim", lan(func(w http.ResponseWriter, r *http.Request) {
		var req lanClaimRequest
		if err := readJSON(r, &req); err != nil {
			writeError(w, http.StatusBadRequest, err)
			return
		}
		claim, err := g.pairings.ClaimLAN(req.Code, req.PublicKey, req.DeviceName, req.OS)
		switch {
		case errors.Is(err, errOff):
			writeError(w, http.StatusServiceUnavailable, err)
		case errors.Is(err, errRateLimited):
			writeError(w, http.StatusTooManyRequests, err)
		case errors.Is(err, errBadName), errors.Is(err, errBadKey):
			writeError(w, http.StatusBadRequest, err)
		case err != nil:
			writeError(w, http.StatusForbidden, errPairingGone)
		default:
			box := g.Box()
			writeJSON(w, http.StatusOK, map[string]any{
				"claim_id": claim.ID, "confirmation": claim.Confirmation,
				"server_public_key": box.PublicKey, "box_name": box.Name, "box_id": box.ID,
			})
		}
	}))
	mux.HandleFunc("GET /v1/pair/lan-claim/{id}", lan(func(w http.ResponseWriter, r *http.Request) {
		state, prov, err := g.pairings.PollClaim(r.PathValue("id"))
		if err != nil {
			writeError(w, http.StatusNotFound, err)
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{"state": state, "provision": prov})
	}))
	return mux
}
