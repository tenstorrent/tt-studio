// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Remote access (Settings → Pair a device): the backend's remote-access API, which every client uses (this page,
// run.py, the desktop apps). The backend forwards to the remote-access service (tt_studio_remote).

const BASE = "/remote-access-api";

export interface RemoteStatus {
  /** false when the remote-access service isn't running at all (TT-Studio needs a restart). */
  available: boolean;
  /** The owner turned remote access on (it starts again with TT-Studio). */
  enabled: boolean;
  /** WireGuard is listening now. */
  running?: boolean;
  /** Why it couldn't start (e.g. its UDP port is taken). */
  error?: string;
  box_name?: string;
  box_id?: string;
  endpoints?: string[];
  lan_address?: string;
  public_endpoint?: string;
  wg_port?: number;
  devices?: number;
  online?: number;
  /** This page was opened through the tunnel: read-only. */
  remote_request?: boolean;
}

export interface RemoteSettings {
  public_endpoint?: string;
  box_name?: string;
}

export interface PairingClaim {
  device_name: string;
  os: string;
  confirmation: string;
  at: number;
}

export interface RemoteDevice {
  id: string;
  name: string;
  os: string;
  address: string;
  paired_via: "link" | "lan";
  created_at: number;
  last_seen: number;
  online: boolean;
}

export interface Pairing {
  id: string;
  state: "open" | "claimed" | "completed" | "rejected" | "expired" | "cancelled";
  code?: string;
  created_at: number;
  expires_at: number;
  claim: PairingClaim | null;
  device: RemoteDevice | null;
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error((data as { error?: string }).error || `${res.status} ${res.statusText}`);
  }
  return data as T;
}

export const getRemoteStatus = () => call<RemoteStatus>("GET", "/status/");
export const enableRemoteAccess = (settings: RemoteSettings = {}) => call<RemoteStatus>("POST", "/enable/", settings);
export const disableRemoteAccess = () => call<RemoteStatus>("POST", "/disable/");
export const updateRemoteSettings = (settings: RemoteSettings) => call<RemoteStatus>("PATCH", "/settings/", settings);
export const createPairing = () => call<{ pairing: Pairing; link: string }>("POST", "/pairings/");
export const getPairing = (id: string) => call<{ pairing: Pairing }>("GET", `/pairings/${id}/`);
export const cancelPairing = (id: string) => call<unknown>("DELETE", `/pairings/${id}/`);
export const decidePairing = (id: string, approve: boolean) =>
  call<{ pairing: Pairing }>("POST", `/pairings/${id}/${approve ? "approve" : "reject"}/`);
export const listDevices = () => call<{ devices: RemoteDevice[] }>("GET", "/devices/");
export const renameDevice = (id: string, name: string) => call<unknown>("PATCH", `/devices/${id}/`, { name });
export const revokeDevice = (id: string) => call<unknown>("DELETE", `/devices/${id}/`);

export interface AppDownload {
  name: string;
  os: "mac" | "windows" | "linux";
  arch: "x64" | "arm64" | "universal";
  kind: string;
  label: string;
  /** An alternative build (the Electron preview), never offered as the main download. */
  preview?: boolean;
  size: number;
  sha256?: string;
  url: string;
}

export interface AppDownloads {
  version: string | null;
  built_at?: string;
  files: AppDownload[];
  releases_url: string;
}

export const getAppDownloads = () => call<AppDownloads>("GET", "/downloads/");
