// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// Settings → Pair a device: turn remote access on or off, generate a pairing code for the TT-Studio desktop app,
// approve LAN claims, and manage paired devices. All of it goes through the backend's remote-access API, the same one
// run.py and the desktop apps use; the tunnel itself is tt_studio_remote (remote-access/, dev-docs/remote-access.md).

import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@tenstorrent/vesper/button";
import { Switch } from "@tenstorrent/vesper/switch";
import { Checkmark, Copy, Globe, Link, Monitor, Trash, Warning } from "@tenstorrent/vesper/icons";
import { TextInput } from "@tenstorrent/vesper/text-input";
import { Typography } from "@tenstorrent/vesper/typography";
import { addToast } from "@tenstorrent/vesper/toast";
import {
  cancelPairing,
  createPairing,
  decidePairing,
  disableRemoteAccess,
  enableRemoteAccess,
  getPairing,
  getAppDownloads,
  getRemoteStatus,
  listDevices,
  renameDevice,
  revokeDevice,
  updateRemoteSettings,
  type AppDownload,
  type Pairing,
  type RemoteDevice,
  type RemoteStatus,
} from "@/src/api/remoteAccessApi";
import { encodeQr } from "@/src/lib/qr";
import { cn } from "@/src/lib/utils";

// The Clipboard API needs a secure context; TT-Studio is often opened over plain HTTP on the LAN.
async function copyText(text: string): Promise<boolean> {
  try {
    if (window.isSecureContext && navigator.clipboard) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through */
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  area.remove();
  return ok;
}

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      variant="tertiary"
      size="sm"
      iconLeft={copied ? <Checkmark /> : <Copy />}
      onClick={async () => {
        if (await copyText(text)) {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        } else {
          addToast({ variant: "danger", content: "Couldn't copy; select the text and copy it instead." });
        }
      }}
    >
      {copied ? "Copied" : label}
    </Button>
  );
}

function QrCode({ text, size = 200 }: { text: string; size?: number }) {
  const qr = useMemo(() => encodeQr(new TextEncoder().encode(text)), [text]);
  if (!qr) return null;
  const quiet = 4;
  const n = qr.size + quiet * 2;
  const cells: string[] = [];
  for (let y = 0; y < qr.size; y++) {
    for (let x = 0; x < qr.size; x++) {
      if (qr.dark[y * qr.size + x]) cells.push(`M${x + quiet},${y + quiet}h1v1h-1z`);
    }
  }
  return (
    <svg
      role="img"
      aria-label="Pairing link as a QR code"
      viewBox={`0 0 ${n} ${n}`}
      width={size}
      height={size}
      shapeRendering="crispEdges"
      className="rounded-vesper-2 bg-white"
    >
      <path d={cells.join("")} fill="#000" />
    </svg>
  );
}

function useCountdown(expiresAt?: number) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!expiresAt) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [expiresAt]);
  if (!expiresAt) return "";
  const left = Math.max(0, Math.floor(expiresAt - now / 1000));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
}

function ago(unix: number) {
  if (!unix) return "never";
  const s = Math.max(0, Math.floor(Date.now() / 1000 - unix));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(unix * 1000).toLocaleDateString();
}

function Section({ title, children, description }: { title: string; description?: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-vesper-3">
      <div className="flex flex-col gap-vesper-1">
        <Typography className="text-vesper-text-primary" variant="heading-sm">{title}</Typography>
        {description && (
          <Typography variant="copy-sm" className="text-vesper-text-secondary">
            {description}
          </Typography>
        )}
      </div>
      {children}
    </section>
  );
}

function ActivePairing({ initial, link, onDone }: { initial: Pairing; link: string; onDone: () => void }) {
  const queryClient = useQueryClient();
  const pairing = useQuery({
    queryKey: ["remote-pairing", initial.id],
    queryFn: () => getPairing(initial.id).then((r) => r.pairing),
    initialData: initial,
    refetchInterval: (q) => (["open", "claimed"].includes(q.state.data?.state ?? "") ? 1500 : false),
  });
  const p = pairing.data ?? initial;
  const countdown = useCountdown(p.expires_at);
  const decide = useMutation({
    mutationFn: (approve: boolean) => decidePairing(p.id, approve),
    onSuccess: (r) => {
      queryClient.setQueryData(["remote-pairing", p.id], r.pairing);
      queryClient.invalidateQueries({ queryKey: ["remote-devices"] });
    },
    onError: (e: Error) => addToast({ variant: "danger", content: e.message }),
  });
  useEffect(() => {
    if (p.state === "completed") {
      queryClient.invalidateQueries({ queryKey: ["remote-devices"] });
    }
  }, [p.state, queryClient]);

  if (p.state === "claimed" && p.claim) {
    return (
      <div className="flex flex-col gap-vesper-4 rounded-vesper-3 border border-vesper-border-accent-base bg-vesper-background-accent-subtle p-vesper-5">
        <Typography className="text-vesper-text-primary" variant="heading-sm">Approve {p.claim.device_name}?</Typography>
        <Typography variant="copy-sm" className="text-vesper-text-secondary">
          A {p.claim.os} device on this network typed the code. Check that it shows exactly this number before you
          approve. If the numbers differ, reject: someone else may be in between.
        </Typography>
        <Typography variant="heading-lg" className="text-vesper-text-primary font-mono tracking-widest">
          {p.claim.confirmation}
        </Typography>
        <div className="flex gap-vesper-3">
          <Button variant="primary" disabled={decide.isPending} onClick={() => decide.mutate(true)}>
            Numbers match: approve
          </Button>
          <Button variant="tertiary" disabled={decide.isPending} onClick={() => decide.mutate(false)}>
            Reject
          </Button>
        </div>
      </div>
    );
  }

  if (p.state !== "open") {
    const message =
      p.state === "completed"
        ? `Paired ${p.device?.name ?? "a device"}${p.device ? ` (${p.device.address})` : ""}.`
        : p.state === "rejected"
          ? "Pairing rejected. Nothing was added."
          : p.state === "cancelled"
            ? "Pairing cancelled."
            : "This code expired. Generate a new one.";
    return (
      <div className="flex items-center justify-between gap-vesper-3 rounded-vesper-3 border border-vesper-border-tertiary p-vesper-4">
        <Typography className="text-vesper-text-primary" variant="copy-md">{message}</Typography>
        <Button variant="tertiary" size="sm" onClick={onDone}>
          Done
        </Button>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-vesper-5 rounded-vesper-3 border border-vesper-border-tertiary p-vesper-5">
      <div className="flex items-center justify-between gap-vesper-3">
        <Typography variant="copy-sm" className="text-vesper-text-secondary">
          Single use. Expires in <span className="font-mono">{countdown}</span>.
        </Typography>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => cancelPairing(p.id).finally(onDone)}
        >
          Cancel
        </Button>
      </div>

      <div className="grid gap-vesper-5 md:grid-cols-2">
        <div className="flex flex-col gap-vesper-3">
          <div className="flex items-center gap-vesper-2 text-vesper-text-primary">
            <Monitor width={16} />
            <Typography className="text-vesper-text-primary" variant="heading-xs">On this network</Typography>
          </div>
          <Typography variant="copy-sm" className="text-vesper-text-secondary">
            In the desktop app choose <b>Add a box → On this network</b>, pick this box and type:
          </Typography>
          <div className="flex flex-wrap items-center gap-vesper-3">
            <Typography variant="heading-lg" className="text-vesper-text-primary font-mono tracking-widest select-all">
              {p.code}
            </Typography>
            {p.code && <CopyButton text={p.code} label="Copy" />}
          </div>
          <Typography variant="copy-xs" className="text-vesper-text-tertiary">
            You'll approve it here after checking a confirmation number.
          </Typography>
        </div>

        <div className="flex flex-col gap-vesper-3">
          <div className="flex items-center gap-vesper-2 text-vesper-text-primary">
            <Globe width={16} />
            <Typography className="text-vesper-text-primary" variant="heading-xs">From anywhere</Typography>
          </div>
          <Typography variant="copy-sm" className="text-vesper-text-secondary">
            Send this link to the device and paste it into <b>Add a box → Pairing link</b>. Treat it like a password.
          </Typography>
          <div className="flex flex-col items-start gap-vesper-3">
            <QrCode text={link} />
            <div className="flex w-full min-w-0 flex-col gap-vesper-2">
              <code className="max-h-28 overflow-auto break-all rounded-vesper-2 border border-vesper-border-tertiary bg-vesper-background-secondary p-vesper-2 font-mono text-[11px] leading-snug text-vesper-text-secondary">
                {link}
              </code>
              <CopyButton text={link} label="Copy link" />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

function DeviceRow({ device }: { device: RemoteDevice }) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(device.name);
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["remote-devices"] });
  const rename = useMutation({
    mutationFn: () => renameDevice(device.id, name.trim()),
    onSuccess: () => {
      setEditing(false);
      refresh();
    },
    onError: (e: Error) => addToast({ variant: "danger", content: e.message }),
  });
  const revoke = useMutation({
    mutationFn: () => revokeDevice(device.id),
    onSuccess: () => {
      addToast({ variant: "success", content: `${device.name} can no longer connect.` });
      refresh();
    },
    onError: (e: Error) => addToast({ variant: "danger", content: e.message }),
  });
  return (
    <li className="flex flex-wrap items-center justify-between gap-vesper-3 border-b border-vesper-border-tertiary py-vesper-3 last:border-0">
      <div className="flex min-w-0 items-center gap-vesper-3">
        <span
          className={cn(
            "inline-block size-2 shrink-0 rounded-full",
            device.online ? "bg-vesper-background-success-base" : "bg-vesper-border-strong"
          )}
          aria-label={device.online ? "online" : "offline"}
        />
        <div className="flex min-w-0 flex-col">
          {editing ? (
            <form
              className="flex gap-vesper-2"
              onSubmit={(e) => {
                e.preventDefault();
                rename.mutate();
              }}
            >
              <TextInput value={name} onChange={(e) => setName(e.target.value)} aria-label="Device name" />
              <Button type="submit" size="sm" disabled={!name.trim() || rename.isPending}>
                Save
              </Button>
            </form>
          ) : (
            <Typography variant="copy-md" className="text-vesper-text-primary truncate">
              {device.name}
            </Typography>
          )}
          <Typography variant="copy-xs" className="text-vesper-text-tertiary">
            {device.os} · {device.address} · paired {ago(device.created_at)} via{" "}
            {device.paired_via === "lan" ? "this network" : "link"} · {device.online ? "online" : `seen ${ago(device.last_seen)}`}
          </Typography>
        </div>
      </div>
      <div className="flex gap-vesper-2">
        {!editing && (
          <Button variant="ghost" size="sm" onClick={() => setEditing(true)}>
            Rename
          </Button>
        )}
        <Button
          variant="ghost"
          size="sm"
          iconLeft={<Trash />}
          disabled={revoke.isPending}
          onClick={() => {
            if (window.confirm(`Unpair ${device.name}? It will lose access right away.`)) revoke.mutate();
          }}
        >
          Unpair
        </Button>
      </div>
    </li>
  );
}


type VisitorOS = "mac" | "windows" | "linux" | "other";

function visitorOS(): VisitorOS {
  const ua = navigator.userAgent.toLowerCase();
  if (ua.includes("mac os") || ua.includes("macintosh")) return "mac";
  if (ua.includes("windows")) return "windows";
  if (ua.includes("linux") && !ua.includes("android")) return "linux";
  return "other";
}

const OS_NAME: Record<string, string> = { mac: "macOS", windows: "Windows", linux: "Linux" };

function formatSize(bytes: number) {
  return bytes >= 1 << 20 ? `${(bytes / (1 << 20)).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

// The preferred download for this visitor: their OS, the main installer kind first.
function recommended(files: AppDownload[], os: VisitorOS): AppDownload | undefined {
  const order: Record<string, string[]> = {
    mac: ["Disk image"],
    windows: ["Installer", "MSI installer"],
    linux: ["AppImage", "Debian/Ubuntu package", "Fedora/RHEL package"],
  };
  const forOS = files.filter((f) => f.os === os);
  const main = forOS.filter((f) => !f.preview);
  const mine = main.length ? main : forOS;
  for (const kind of order[os] ?? []) {
    const hit = mine.find((f) => f.kind === kind && f.arch !== "arm64") ?? mine.find((f) => f.kind === kind);
    if (hit) return hit;
  }
  return mine[0];
}

function DownloadButton({ file, primary }: { file: AppDownload; primary?: boolean }) {
  return (
    <a
      href={file.url}
      download={file.name}
      className={cn(
        "flex min-w-0 items-center justify-between gap-vesper-3 rounded-vesper-2 border px-vesper-4 py-vesper-3 no-underline transition-colors",
        primary
          ? "border-vesper-border-accent-base bg-vesper-background-accent-subtle hover:bg-vesper-background-accent-base"
          : "border-vesper-border-tertiary hover:bg-vesper-background-secondary"
      )}
    >
      <span className="flex min-w-0 flex-col">
        <Typography variant="copy-sm-bold" className="text-vesper-text-primary">
          {primary ? `Download for ${OS_NAME[file.os]}` : file.label}
        </Typography>
        <Typography variant="copy-xs" className="truncate text-vesper-text-tertiary">
          {primary ? `${file.kind} · ${file.arch} · ` : ""}
          {formatSize(file.size)} · {file.name}
        </Typography>
      </span>
    </a>
  );
}

function GetTheApp() {
  const downloads = useQuery({ queryKey: ["app-downloads"], queryFn: getAppDownloads, staleTime: 60_000 });
  const os = visitorOS();
  const files = downloads.data?.files ?? [];
  const best = recommended(files, os);
  const others = files.filter((f) => f !== best);
  return (
    <Section
      title="Get the app"
      description="Install the TT-Studio desktop app on the computer you want to use, then pair it with this box below."
    >
      {downloads.isLoading ? (
        <Typography variant="copy-sm" className="text-vesper-text-secondary">
          Loading…
        </Typography>
      ) : files.length ? (
        <div className="flex flex-col gap-vesper-3">
          {best ? (
            <div className="max-w-md">
              <DownloadButton file={best} primary />
            </div>
          ) : (
            <Typography variant="copy-sm" className="text-vesper-text-secondary">
              There's no build for {OS_NAME[os] ?? "this system"} on this box. Other systems:
            </Typography>
          )}
          {others.length > 0 && (
            <details className="group">
              <summary className="cursor-pointer select-none">
                <Typography as="span" variant="copy-sm" className="text-vesper-text-link-default">
                  Other systems ({others.length})
                </Typography>
              </summary>
              <div className="mt-vesper-3 grid gap-vesper-2 md:grid-cols-2">
                {others.map((f) => (
                  <DownloadButton key={f.name} file={f} />
                ))}
              </div>
            </details>
          )}
          <Typography variant="copy-xs" className="text-vesper-text-tertiary">
            Version {downloads.data?.version ?? "unknown"}. Served by this box. Releases are also on{" "}
            <a className="text-vesper-text-link-default" href={downloads.data?.releases_url} target="_blank" rel="noreferrer">
              GitHub
            </a>
            .
          </Typography>
        </div>
      ) : (
        <div className="flex flex-col gap-vesper-3 rounded-vesper-3 border border-vesper-border-tertiary p-vesper-5">
          <Typography variant="copy-md" className="text-vesper-text-primary">
            No desktop-app installers on this box yet.
          </Typography>
          <Typography variant="copy-sm" className="text-vesper-text-secondary">
            Get them from a{" "}
            <a className="text-vesper-text-link-default" href={downloads.data?.releases_url} target="_blank" rel="noreferrer">
              TT-Studio release
            </a>{" "}
            or a CI build, then offer them here for every computer on your network:
          </Typography>
          <code className="block break-all rounded-vesper-2 border border-vesper-border-tertiary bg-vesper-background-secondary p-vesper-3 font-mono text-sm text-vesper-text-primary">
            python run.py remote-access publish-app &lt;folder-with-installers&gt;
          </code>
        </div>
      )}
    </Section>
  );
}

/** The on/off switch and the settings that go with it (public address for use away from home). */
function RemoteAccessCard({ status }: { status: RemoteStatus }) {
  const queryClient = useQueryClient();
  const [publicEndpoint, setPublicEndpoint] = useState(status.public_endpoint ?? "");
  useEffect(() => setPublicEndpoint(status.public_endpoint ?? ""), [status.public_endpoint]);
  const refresh = (s: RemoteStatus) => {
    queryClient.setQueryData(["remote-status"], { ...s, available: true, remote_request: status.remote_request });
    queryClient.invalidateQueries({ queryKey: ["remote-devices"] });
  };
  const toggle = useMutation({
    mutationFn: (on: boolean) => (on ? enableRemoteAccess() : disableRemoteAccess()),
    onSuccess: refresh,
    onError: (e: Error) => addToast({ variant: "danger", content: e.message }),
  });
  const save = useMutation({
    mutationFn: () => updateRemoteSettings({ public_endpoint: publicEndpoint.trim() }),
    onSuccess: (s) => {
      refresh(s);
      addToast({ variant: "success", content: "Saved." });
    },
    onError: (e: Error) => addToast({ variant: "danger", content: e.message }),
  });
  const readOnly = !!status.remote_request;
  const on = !!status.running;
  const port = status.wg_port ?? 27343;
  const dirty = publicEndpoint.trim() !== (status.public_endpoint ?? "");

  return (
    <div className="flex flex-col gap-vesper-4 rounded-vesper-3 border border-vesper-border-tertiary p-vesper-5">
      <div className="flex flex-wrap items-center justify-between gap-vesper-3">
        <div className="flex flex-col gap-vesper-1">
          <Typography variant="label-md-bold" className="text-vesper-text-primary">
            Remote access {on ? "is on" : "is off"}
          </Typography>
          <Typography variant="copy-sm" className="text-vesper-text-secondary">
            {on
              ? `Paired desktops reach this box over WireGuard (UDP ${port})${status.public_endpoint ? ", at home or away" : " on this network"}.`
              : "Nothing accepts tunnels. Turn it on to pair the desktop app."}
          </Typography>
        </div>
        <Switch
          label={on ? "On" : "Off"}
          checked={on || (toggle.isPending && toggle.variables === true)}
          disabled={readOnly || toggle.isPending}
          onChange={(e) => toggle.mutate(e.target.checked)}
        />
      </div>

      {status.enabled && !on && status.error && (
        <div className="flex items-start gap-vesper-2">
          <Warning width={16} className="mt-0.5 shrink-0 text-vesper-text-warning" />
          <Typography variant="copy-sm" className="text-vesper-text-primary">
            Remote access couldn't start: {status.error}
          </Typography>
        </div>
      )}

      {!readOnly && (
        <div className="flex flex-col gap-vesper-2">
          <Typography variant="label-sm-bold" className="text-vesper-text-primary">
            Away from home (optional)
          </Typography>
          <Typography variant="copy-xs" className="text-vesper-text-secondary">
            Your public IP address or a dynamic-DNS name. Then forward UDP {port} on your router to{" "}
            {status.lan_address ?? "this box"}, and nothing else. Leave it empty to pair and connect on this network
            only.
          </Typography>
          <div className="flex max-w-xl flex-wrap items-center gap-vesper-2">
            <div className="min-w-[16rem] flex-1">
              <TextInput
                value={publicEndpoint}
                onChange={(e) => setPublicEndpoint(e.target.value)}
                placeholder="myhome.example.net or 203.0.113.7"
                aria-label="Public address"
              />
            </div>
            <Button variant="tertiary" disabled={!dirty || save.isPending} onClick={() => save.mutate()}>
              Save
            </Button>
          </div>
          {on && dirty && (
            <Typography variant="copy-xs" className="text-vesper-text-tertiary">
              Devices paired from now on get the new address; pair existing devices again to give them it.
            </Typography>
          )}
        </div>
      )}
    </div>
  );
}

export function PairDevice() {
  const status = useQuery({ queryKey: ["remote-status"], queryFn: getRemoteStatus, refetchInterval: 15000 });
  const s = status.data;
  const devices = useQuery({
    queryKey: ["remote-devices"],
    queryFn: () => listDevices().then((r) => r.devices),
    enabled: !!s?.available,
    refetchInterval: 10000,
  });
  const [active, setActive] = useState<{ pairing: Pairing; link: string } | null>(null);
  const create = useMutation({
    mutationFn: createPairing,
    onSuccess: (r) => setActive(r),
    onError: (e: Error) => addToast({ variant: "danger", content: e.message }),
  });
  // Turning remote access off cancels any pairing in progress.
  useEffect(() => {
    if (s && !s.running) setActive(null);
  }, [s]);

  if (status.isLoading) {
    return <Typography className="text-vesper-text-primary" variant="copy-sm">Loading…</Typography>;
  }
  if (!s?.available) {
    return (
      <div className="flex max-w-4xl flex-col gap-vesper-8">
        <GetTheApp />
        <div className="flex items-start gap-vesper-2">
          <Warning width={16} className="mt-0.5 shrink-0 text-vesper-text-warning" />
          <Typography className="text-vesper-text-primary" variant="copy-md">
            {s?.error ?? status.error?.message ?? "The remote-access service isn't answering."}
          </Typography>
        </div>
      </div>
    );
  }

  return (
    <div className="flex max-w-4xl flex-col gap-vesper-8">
      <GetTheApp />
      <Section
        title="Pair a device"
        description="Connect the TT-Studio desktop app on another computer to this box, at home or away, through an encrypted WireGuard tunnel. A paired device reaches the TT-Studio UI, the coding-agent gateway and marketplace apps, nothing else."
      >
        <RemoteAccessCard status={s} />
        {s.running && (
          <>
            <Typography variant="copy-sm" className="text-vesper-text-secondary">
              This box: <b>{s.box_name}</b> <span className="font-mono">({s.box_id})</span>
              {s.endpoints?.length ? <> · {s.endpoints.join(", ")}</> : null}
            </Typography>
            {s.remote_request ? (
              <Typography variant="copy-sm" className="text-vesper-text-secondary">
                You're connected through the tunnel. Pairing new devices, unpairing and turning remote access on or
                off are only available on the box's own network.
              </Typography>
            ) : active ? (
              <ActivePairing initial={active.pairing} link={active.link} onDone={() => setActive(null)} />
            ) : (
              <div>
                <Button variant="primary" iconLeft={<Link />} disabled={create.isPending} onClick={() => create.mutate()}>
                  Generate pairing code
                </Button>
              </div>
            )}
          </>
        )}
      </Section>

      <Section title="Paired devices">
        {devices.isLoading ? (
          <Typography className="text-vesper-text-primary" variant="copy-sm">Loading…</Typography>
        ) : devices.data?.length ? (
          <ul className="flex flex-col">
            {devices.data.map((d) => (
              <DeviceRow key={d.id} device={d} />
            ))}
          </ul>
        ) : (
          <Typography variant="copy-sm" className="text-vesper-text-secondary">
            {s.running
              ? "No devices yet. Generate a code above and pair the desktop app."
              : "No devices yet. Turn remote access on to pair the desktop app."}
          </Typography>
        )}
      </Section>
    </div>
  );
}
