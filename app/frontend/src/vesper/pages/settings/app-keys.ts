// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

/** Path, relative to the TT-Studio origin, of the OpenAI-compatible API. */
export const OPENAI_BASE_PATH = "/models-api/openai/v1";

/** Placeholder shown in examples; never a real key. */
export const PLACEHOLDER_KEY = "tts-YOUR-API-KEY";

export const NAME_MAX_LENGTH = 64;
export const MAX_KEYS = 32;
export const RPM_LIMIT_MAX = 10_000;

export const EXPIRY_OPTIONS = [
  { value: "never", label: "Never expires" },
  { value: "7", label: "Expires in 7 days" },
  { value: "30", label: "Expires in 30 days" },
  { value: "90", label: "Expires in 90 days" },
  { value: "365", label: "Expires in 1 year" },
] as const;

/** The base URL clients should use, for the origin TT-Studio is served from. */
export function openAIBaseUrl(origin: string): string {
  return `${origin.replace(/\/+$/, "")}${OPENAI_BASE_PATH}`;
}

/** Days until expiry for an EXPIRY_OPTIONS value, or null for never. */
export function expiryDays(value: string): number | null {
  const days = Number(value);
  return Number.isInteger(days) && days > 0 ? days : null;
}

/**
 * A requests-per-minute limit typed by the user: blank is "no limit" (null),
 * a whole number in range is the limit, anything else is invalid (undefined).
 */
export function parseRpmLimit(text: string): number | null | undefined {
  const trimmed = text.trim();
  if (trimmed === "") return null;
  if (!/^\d+$/.test(trimmed)) return undefined;
  const value = Number(trimmed);
  return value >= 1 && value <= RPM_LIMIT_MAX ? value : undefined;
}

export function formatTimestamp(seconds: number | null): string {
  if (seconds === null) return "Never";
  return new Date(seconds * 1000).toLocaleString();
}

export function curlExample(baseUrl: string): string {
  return `curl ${baseUrl}/chat/completions \\
  -H "Authorization: Bearer ${PLACEHOLDER_KEY}" \\
  -H "Content-Type: application/json" \\
  -d '{
    "model": "<deployed model name>",
    "messages": [{ "role": "user", "content": "Hello!" }]
  }'`;
}

export function pythonExample(baseUrl: string): string {
  return `from openai import OpenAI

client = OpenAI(base_url="${baseUrl}", api_key="${PLACEHOLDER_KEY}")
reply = client.chat.completions.create(
    model="<deployed model name>",
    messages=[{"role": "user", "content": "Hello!"}],
)
print(reply.choices[0].message.content)`;
}
