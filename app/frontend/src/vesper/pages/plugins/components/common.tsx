// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useEffect, useRef, useState, type ComponentType, type ReactNode, type SVGProps } from "react";
import {
  AI,
  AIModel,
  AIVideoGen,
  Bolt,
  Checkmark,
  Copy,
  Grid,
  Microphone,
  Monitor,
  Size,
  Document,
  Tensix,
} from "@tenstorrent/vesper/icons";
import { IconButton } from "@tenstorrent/vesper/icon-button";
import { Tag } from "@tenstorrent/vesper/tag";
import { Tooltip } from "@tenstorrent/vesper/tooltip";
import { Typography } from "@tenstorrent/vesper/typography";
import { cn } from "@/src/lib/utils";
import type { PluginContributions, PluginInfo } from "@/src/plugins/types";
import { contributionLabels, pluginStatusTag } from "./utils";

// ---- icons ------------------------------------------------------------------------------------

const GENERIC_ICONS: Record<string, ComponentType<SVGProps<SVGSVGElement>>> = {
  cube: Tensix,
  sparkles: AI,
  music: Microphone,
  audio: Microphone,
  chart: Monitor,
  video: AIVideoGen,
  model: AIModel,
  wand: Bolt,
  bolt: Bolt,
  puzzle: Grid,
  tag: Document,
  scale: Size,
};

/** A plugin's own icon, a named generic icon, or the default. Drawn on a soft tile. */
export function PluginIcon({
  url,
  name,
  size = "md",
  className,
}: {
  url?: string | null;
  name?: string | null;
  size?: "sm" | "md" | "lg";
  className?: string;
}) {
  const [broken, setBroken] = useState(false);
  const Generic = GENERIC_ICONS[name ?? ""] ?? Grid;
  const box = { sm: "w-8 h-8", md: "w-10 h-10", lg: "w-14 h-14" }[size];
  const glyph = { sm: "w-4 h-4", md: "w-5 h-5", lg: "w-7 h-7" }[size];
  return (
    <span
      aria-hidden
      className={cn(
        "shrink-0 inline-flex items-center justify-center rounded-vesper-2 border border-vesper-border-tertiary bg-vesper-tint-neutral-200 text-vesper-icon-primary",
        box,
        className
      )}
    >
      {url && !broken && /(\.svg|\/icon)($|\?)/i.test(url) ? (
        // Plugin SVG icons are monochrome line art drawn with currentColor, which an <img> can't inherit. Use the
        // SVG as a mask over the text colour so it follows the light/dark theme like core's icons.
        <span
          className={cn(glyph, "bg-current")}
          style={{
            maskImage: `url("${url}")`,
            WebkitMaskImage: `url("${url}")`,
            maskSize: "contain",
            WebkitMaskSize: "contain",
            maskRepeat: "no-repeat",
            WebkitMaskRepeat: "no-repeat",
            maskPosition: "center",
            WebkitMaskPosition: "center",
          }}
        />
      ) : url && !broken ? (
        <img src={url} alt="" onError={() => setBroken(true)} className={cn(glyph, "object-contain")} />
      ) : (
        <Generic className={glyph} />
      )}
    </span>
  );
}

// ---- status -------------------------------------------------------------------------------------

export function StatusTag({ plugin, size = "sm" }: { plugin: PluginInfo; size?: "sm" | "md" }) {
  const status = pluginStatusTag(plugin);
  const tag = (
    <Tag size={size} variant={status.variant}>
      {status.label}
    </Tag>
  );
  return status.detail ? (
    <Tooltip content={status.detail} maxWidth={320}>
      {tag}
    </Tooltip>
  ) : (
    tag
  );
}

// ---- contribution summary ------------------------------------------------------------------------

export function ContributionTags({ contributes, className }: { contributes: PluginContributions; className?: string }) {
  const labels = contributionLabels(contributes);
  if (labels.length === 0) return null;
  return (
    <div className={cn("flex flex-wrap gap-vesper-2", className)}>
      {labels.map((label) => (
        <Tag key={label} size="sm" variant={label === "Backend code" ? "warning-subtle" : "default"}>
          {label}
        </Tag>
      ))}
    </div>
  );
}

// ---- commands ---------------------------------------------------------------------------------------

/** Copy text, also over plain HTTP (no Clipboard API outside secure contexts, e.g. TT-Studio on a LAN IP). */
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall through to the legacy path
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

/** One or more shell commands in a copyable block. */
export function CommandBlock({ commands, className }: { commands: string[]; className?: string }) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);
  const text = commands.join("\n");
  return (
    <div
      className={cn(
        "relative flex items-start rounded-vesper-2 border border-vesper-border-tertiary bg-vesper-tint-neutral-200",
        className
      )}
    >
      {/* One line per command; long paths wrap (hanging indent under the "$ ") instead of hiding off the edge. */}
      <div className="flex-1 min-w-0 py-vesper-3 pl-vesper-4 pr-vesper-12 m-0 flex flex-col gap-vesper-1">
        {commands.map((c, i) => (
          <Typography
            key={i}
            as="code"
            variant="copy-xs-mono"
            className="block text-vesper-text-primary whitespace-pre-wrap break-all pl-[2ch] -indent-[2ch]"
          >
            {`$ ${c}`}
          </Typography>
        ))}
      </div>
      <IconButton
        className="absolute top-vesper-1 right-vesper-1"
        variant="ghost"
        size="xs"
        type="button"
        icon={copied ? <Checkmark /> : <Copy />}
        aria-label={copied ? "Copied" : commands.length > 1 ? "Copy commands" : "Copy command"}
        onClick={async () => {
          if (await copyText(text)) {
            setCopied(true);
            if (timer.current) clearTimeout(timer.current);
            timer.current = setTimeout(() => setCopied(false), 2000);
          }
        }}
      />
    </div>
  );
}

// ---- layout bits ------------------------------------------------------------------------------------

export function Section({
  title,
  description,
  action,
  children,
}: {
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-col gap-vesper-4">
      <div className="flex items-end justify-between gap-vesper-4">
        <div className="flex flex-col gap-vesper-1 min-w-0">
          <Typography variant="label-md-bold" className="text-vesper-text-primary">
            {title}
          </Typography>
          {description && (
            <Typography variant="copy-xs" className="text-vesper-text-tertiary">
              {description}
            </Typography>
          )}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}

/** A bordered list whose rows are separated by rules. */
export function RowList({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <ul
      className={cn(
        "flex flex-col rounded-vesper-2 border border-vesper-border-tertiary divide-y divide-vesper-border-tertiary",
        className
      )}
    >
      {children}
    </ul>
  );
}

export function Muted({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <Typography variant="copy-xs" className={cn("text-vesper-text-tertiary", className)}>
      {children}
    </Typography>
  );
}
