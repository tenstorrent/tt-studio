// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

// What someone pasted to find a model: a Hugging Face link or an `owner/name`
// id. The backend parses it again with the same rules
// (`app/backend/docker_control/hf_lookup.py`, whose tests cover these cases);
// keep the two in step.

const MAX_INPUT_LENGTH = 512;
/** Hugging Face caps owner and repo names at 96 characters each */
const MAX_SEGMENT_LENGTH = 96;
const LINK_RE =
  /^(?:https?:\/\/)?(?:www\.)?(?:huggingface\.co|hf\.co)(?:\/(.*))?$/i;
const REPO_RE = /^[\w.-]+\/[\w.-]+$/;
/** Hub pages for things that are not models */
const NON_MODEL_PREFIXES = new Set([
  "datasets",
  "spaces",
  "collections",
  "docs",
  "papers",
]);

function isValidRepo(repo: string) {
  if (!REPO_RE.test(repo) || repo.includes("..")) return false;
  return repo
    .split("/")
    .every(
      (part) =>
        part.length > 0 &&
        part.length <= MAX_SEGMENT_LENGTH &&
        !part.startsWith("-") &&
        !part.startsWith(".")
    );
}

/**
 * `owner/name` from a pasted Hugging Face link
 * (`https://huggingface.co/[models/]owner/name[/tree/…][?…][#…]`, `hf.co/owner/name`)
 * or a bare `owner/name`; null when it's neither.
 */
export function parseModelInput(text: string): string | null {
  let t = text.trim();
  if (!t || t.length > MAX_INPUT_LENGTH) return null;
  const link = t.match(LINK_RE);
  if (link) {
    const parts = (link[1] ?? "").split(/[?#]/)[0].split("/").filter(Boolean);
    if (parts[0] === "models") parts.shift();
    if (parts.length < 2 || NON_MODEL_PREFIXES.has(parts[0].toLowerCase()))
      return null;
    t = `${parts[0]}/${parts[1]}`;
  }
  t = t.replace(/\/+$/, "");
  return isValidRepo(t) ? t : null;
}

/** The repo's public page; always the real Hub over https */
export function hfPageUrl(repo: string) {
  return `https://huggingface.co/${repo}`;
}
