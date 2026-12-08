// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/** An http(s) URL to open in a new tab, or null for anything else. */
export function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:"
      ? parsed.href
      : null;
  } catch {
    return null;
  }
}

const RELATIVE = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["week", 7 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
];

/** Unix seconds or an ISO date -> `3 days ago`, `last week`, `just now` */
export function timeAgo(
  value: string | number | null | undefined,
  now = Date.now()
) {
  if (value === null || value === undefined || value === "") return "";
  const ms = typeof value === "number" ? value * 1000 : Date.parse(value);
  if (Number.isNaN(ms)) return "";
  const seconds = Math.round((ms - now) / 1000);
  for (const [unit, size] of UNITS) {
    if (Math.abs(seconds) >= size) {
      return RELATIVE.format(Math.trunc(seconds / size), unit);
    }
  }
  return "just now";
}

/** A feed topic tag as a label: `ai-models` -> `AI models` */
export function topicLabel(topic: string) {
  const text = topic
    .replace(/-/g, " ")
    .replace(/\bai\b/g, "AI")
    .replace(/\bhw\b/g, "hardware")
    .replace(/\briscv\b/g, "RISC-V");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * The feed's light Markdown as text segments: odd segments were inside
 * `backticks` (shown as code), and `**` bold markers are dropped.
 */
export function summarySegments(text: string) {
  return text.replace(/\*\*/g, "").split("`");
}
