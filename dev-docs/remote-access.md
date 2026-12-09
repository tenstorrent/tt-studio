# Remote access

Remote access lets the TT-Studio desktop app use a TT-Studio box from another computer, on the same network or
from anywhere, through an encrypted WireGuard tunnel. The box owner turns it on in **Settings → Pair a device**,
pairs each computer once, and can revoke any of them at any time.

A browser can't run WireGuard, so the web UI keeps working exactly as before on the LAN; remote access is only
through the desktop app.

## Using it

### Turn it on

In TT-Studio, open **Settings → Pair a device** and flip the **Remote access** switch. That's all that's needed for
computers on the box's network.

For use away from home, also:

1. Enter the box's public address in **Away from home**: a dynamic-DNS name (`myhome.example.net`) or a public IP.
2. On the router, forward **UDP 27343** to the box. Forward nothing else.

Devices paired after you save the public address get it; pair a device again to give it to one paired earlier.

Turning remote access off ends every tunnel at once and cancels any pairing in progress. Paired devices are kept
and reconnect when it's turned back on.

The same controls are available from the box's terminal, for headless boxes. They call the same API as the
Settings page, so TT-Studio must be running:

```bash
python run.py remote-access enable [--endpoint myhome.example.net] [--name "Lab box"]
python run.py remote-access disable
python run.py remote-access status
python run.py remote-access pair        # prints a code and a link, approves claims in the terminal
python run.py remote-access revoke DEVICE_ID
```

### Pair a computer

Install the desktop app first; **Get the app** at the top of the same Settings page offers the installers the box
has (see [Desktop app downloads](#desktop-app-downloads)). Then press **Generate pairing code**. A code is good for
10 minutes and pairs one device.

- **On the same network:** in the desktop app, choose **Pair a box → On this network**. The app lists boxes it finds
  (or type the box's address), then enter the short code (`XXXX-XXXX`). Both the app and the Settings page show a
  6-digit confirmation number. If they match, press **Approve** on the box.
- **From anywhere:** copy the pairing link and paste it into the desktop app under **Pair a box → Pairing link**
  (the QR code on the page holds the same link). The link pairs on its own, with no approval step, so treat it like
  a password.

Either way the app ends up with its own WireGuard key, kept in the operating system's keychain, and connects. The
**Paired devices** list shows each device with its tunnel address and when it was last seen, and lets you rename or
unpair it.

## How it works

```
 desktop app (any computer)                     the box
 ┌──────────────────────────┐   UDP 27343   ┌───────────────────────────────────────────────┐
 │ webview → 127.0.0.1:3000 │══ WireGuard ══│ tt_studio_remote (tt_studio_network)          │
 │ tt-studio-tunnel sidecar │               │   userspace TCP/IP stack holding A=10.79.0.1  │
 │   loopback 3000, 4000,   │               │   A:3000 → tt_studio_frontend (UI + API)      │
 │   3080-3099 → A:same     │               │   A:4000 → tt_studio_litellm                  │
 └──────────────────────────┘               │   A:3080-3099 → marketplace app containers    │
                                            │   A:9444 tunnel API (pairing, ping, unlink)   │
                                            │   admin socket ◄── backend (/remote-access/)  │
                                            ├───────────────────────────────────────────────┤
                                            │ tt_studio_remote_discovery (host network)     │
                                            │   mDNS _tt-studio._tcp while on; reports the  │
                                            │   box's LAN address and host name             │
                                            └───────────────────────────────────────────────┘
```

### Services

Both services come from one image built from [`remote-access/`](../remote-access) (a Go module) and are part of
[`app/docker-compose.yml`](../app/docker-compose.yml). They always run with TT-Studio; remote access being "off" is
runtime state, not a missing container.

- **`tt_studio_remote`** runs on `tt_studio_network` like TT-Studio's other services. Docker publishes its WireGuard
  port, so the host firewall treats it like TT-Studio's other ports. While remote access is off, nothing listens
  behind that port. While on, WireGuard (wireguard-go) terminates in a userspace TCP/IP stack (gVisor netstack), the
  same approach the desktop client uses. The service needs no TUN device and no capabilities.
- **`tt_studio_remote_discovery`** runs on the host's network because multicast and the box's real LAN address need
  it. It advertises the box over mDNS only while remote access is on, and tells the service the box's LAN address
  (put first in each device's endpoints) and host name (the default box name). It opens no ports of its own.

Both start as root only long enough for the entrypoint to hand their state folder to an unprivileged user, then run
as that user with `no-new-privileges`.

### Inside the tunnel

The tunnel subnet is `10.79.0.0/24` and the box is the origin `A = 10.79.0.1`. WireGuard ties every peer to one
address, so the source address of a connection says who opened it:

| Peers | Addresses | May reach on A |
|---|---|---|
| Paired devices | `10.79.0.2`–`.199` | 3000 (UI and API), 4000 (LiteLLM), 3080–3099 (marketplace apps), 9444 (tunnel API) |
| Bootstrap peers (one per open pairing link) | `10.79.0.200`–`.254` | 9444 only |

Those ports are the only listeners on A; nothing else is reachable, because there's no host network behind the
tunnel, only the service's own stack. Each listener also checks the caller's address against the paired-device list,
so a bootstrap peer that opens the UI port is turned away and a revoked device is cut off immediately.

The desktop app forwards the same port numbers on its own loopback, so the TT-Studio UI runs at
`http://127.0.0.1:3000` on the laptop. That's a secure context (the microphone works), and the UI's own URLs need no
changes.

The UI relay adds `X-TT-Remote: 1` (and `X-TT-Remote-Device`) to every request it passes on. The backend uses it
to keep tunnelled requests read-only for remote access (see [Security](#security)).

### Pairing

**Short code, same network.** The app makes its key pair and sends
`POST /remote-access-api/v1/pair/lan-claim {code, public_key, device_name, os}` to the box's TT-Studio port. The box
answers with its WireGuard public key and a claim id. Both sides compute the confirmation number from
`SHA-256(box key ‖ device key ‖ code)`, so a man in the middle who swaps either key changes the number. The owner
approves in Settings; the app polls the claim and receives its tunnel address and the box's endpoints. Claims are
accepted only from private (RFC 1918) or loopback addresses, never through the tunnel, and are rate limited to
10 a minute.

**Link, from anywhere.** A link is `tt-studio-pair:` plus base64url JSON carrying the box name and id, its
endpoints, its WireGuard public key, a one-use bootstrap private key and address, the pairing id, a 128-bit secret
and the expiry. The app brings the tunnel up as the bootstrap peer and calls `POST http://A:9444/v1/pair/complete`
with the pairing id, the secret and its own new public key. The box checks the secret in constant time, registers
the device, and returns its configuration. The bootstrap peer is removed 30 seconds later (long enough for the
answer to arrive), or when the code expires or is used on the LAN.

Pairings live in memory only: restarting the service invalidates every outstanding code and link.

## API

The backend's remote-access API is the one every client uses: the Settings page, `run.py remote-access` and the
desktop apps' LAN pairing. It's mounted at `/remote-access/` on the backend and reached as `/remote-access-api/`
through the UI port (nginx in production, the Vite proxy in dev mode). The views
([`app/backend/remote_access/views.py`](../app/backend/remote_access/views.py)) forward to the service over a Unix
socket; the service holds all the state.

| Method and path | What it does | Through the tunnel |
|---|---|---|
| `GET status/` | On/off, running, box name and id, endpoints, LAN address, public address, port, device counts, last start error | allowed |
| `POST enable/` | Turn on; optional `{public_endpoint, box_name}` | refused |
| `POST disable/` | Turn off | refused |
| `PATCH settings/` | `{public_endpoint, box_name}` without switching | refused |
| `GET`, `POST pairings/` | List pairings; create a code and link | refused |
| `GET`, `DELETE pairings/<id>/` | Read one (with its code); cancel it | refused |
| `POST pairings/<id>/approve/`, `reject/` | Decide a LAN claim | refused |
| `GET devices/` | Paired devices | allowed |
| `PATCH`, `DELETE devices/<id>/` | Rename; revoke | refused |
| `GET v1/box`, `POST v1/pair/lan-claim`, `GET v1/pair/lan-claim/<id>` | LAN pairing for the desktop apps | refused |
| `GET downloads/`, `GET downloads/<name>` | Desktop app installers on the box | allowed |

The service's own management API on the socket (`/admin/...` and `/v1/...`) isn't meant for clients. It has no
authentication of its own: access to its folder is the boundary.

## Security

- **What's encrypted.** Everything a paired desktop app does goes through WireGuard, on the LAN and away. A browser
  on `http://box:3000` is plain HTTP on the LAN, exactly as before this feature. The short-code claim is plain HTTP
  too; that's acceptable because the device's private key never leaves it and the confirmation number exposes a
  swapped key, but the code itself is visible on the LAN until it's used or expires.
- **What a device reaches.** Only the listeners described in [Inside the tunnel](#inside-the-tunnel). Model ports,
  the backend's own port, the inference server and SSH aren't reachable through the tunnel.
- **No login yet.** TT-Studio has no user accounts, so anyone who can open TT-Studio on the LAN can turn remote
  access on and pair a device. Mitigations: codes are single use and expire after 10 minutes, a LAN claim needs the
  owner to approve a matching number, the device list shows every device, and revoking takes effect immediately.
  Requests that arrived through the tunnel can't turn remote access on or off, pair, or revoke anything.
- **Only one port is ever public:** UDP 27343, and only if you forward it. LAN pairing uses the normal TT-Studio
  port. The service's management socket isn't on any network.
- **Secrets.** The box's WireGuard private key, the device list and the settings live in
  `tt_studio_persistent_volume/remote_access/` (mode 0700, owned by the service's user). Devices keep their private
  key in the OS keychain. Nothing logs keys, links, codes or secrets.

## Files, configuration and operations

`tt_studio_persistent_volume/remote_access/` holds:

| File | Contents |
|---|---|
| `server.key` | The box's WireGuard private key (hex). Its public key determines the box id. Delete it only to make every paired device invalid. |
| `devices.json` | Paired devices: id, name, OS, public key, tunnel address, how and when paired, last seen |
| `settings.json` | On/off, public address, box name |
| `admin.sock` | The management socket the backend and the discovery helper use |

`--purge-all` removes it with the rest of the persistent volume; `--stop` keeps it.

Optional `.env` settings (restart TT-Studio after changing them):

| Variable | Default | Effect |
|---|---|---|
| `TT_REMOTE_WG_PORT` | `27343` | The UDP port published on the box (and the one to forward on the router) |
| `TT_REMOTE_LAN_ADDRESS` | reported by the discovery helper | The LAN address put in devices' endpoints, for boxes where the helper picks the wrong interface |
| `TT_REMOTE_BOX_NAME` | the host name | The default box name; a name set in Settings still wins |

Images: `remote-access` is published to GHCR with TT-Studio's other images
([`publish-images.yml`](../.github/workflows/publish-images.yml)). When it can't be pulled, or `remote-access/` has
local changes, `run.py` builds it.

## Desktop app downloads

**Get the app** lists installers the box serves from `tt_studio_persistent_volume/desktop_downloads/`. Put them there
from a local build or a downloaded CI or release artifact:

```bash
python run.py remote-access publish-app <folder-with-installers>
```

It copies the `.dmg`, `-setup.exe`, `.msi`, `.AppImage`, `.deb` and `.rpm` files it finds and writes `manifest.json`
with each file's platform, kind and SHA-256. The page offers the installer for the visitor's OS first. When the box
has none, it links to the GitHub releases.

## Development

- **Go module** ([`remote-access/`](../remote-access)):
  - `cmd/tt-studio-remote` — the service and, as `tt-studio-remote discovery`, its LAN helper.
  - `cmd/tt-studio-tunnel` — the desktop apps' sidecar: `discover`, `pair`, `pair-lan`, `up`, `unlink`, with NDJSON
    events on stdout.
  - `client/` — the userspace tunnel client the sidecar uses.
  - `internal/pairing` — keys, links, codes, confirmation numbers, device configs.
  - `internal/layout` — the tunnel's addresses and ports, shared by both ends.
  - `cmd/desktop-sim` — an end-to-end check to run from another machine: it pairs like the desktop app, then
    reports what the tunnel can and can't reach.
- **Tests:** `cd remote-access && go test -race ./...` (unit tests plus a real tunnel end to end on loopback:
  both pairing flows, what peers can't reach, revoking, off and on again). Backend:
  `cd app/backend && pytest remote_access`.
- **Dev mode:** `python run.py --dev` builds and starts both services like the others. After changing Go code,
  rebuild with `docker compose ... build tt_studio_remote` and recreate the two containers.

## Troubleshooting

- **"The remote-access service isn't running."** The `tt_studio_remote` container is missing or stopped. Restart
  TT-Studio (`python run.py`), and check `docker logs tt_studio_remote`.
- **"Remote access couldn't start: … in use."** Another program holds the WireGuard port. Free it, or set
  `TT_REMOTE_WG_PORT` and restart TT-Studio. The service retries every 30 seconds.
- **The desktop app finds no box.** Remote access must be on. Some networks (guest Wi-Fi, many corporate networks)
  block mDNS; type the box's address instead.
- **Pairing works but the app can't connect.** The app tries the LAN endpoint first, then the public one. Away from
  home, check the public address in Settings and the router's UDP forward. On the LAN, check that the LAN address
  in Settings is the box's real address; if not, set `TT_REMOTE_LAN_ADDRESS`.
