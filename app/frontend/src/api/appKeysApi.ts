// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import axios from "axios";

const APP_KEYS_URL = "/models-api/app-keys/";

/** An app key as the backend lists it: never the secret itself. */
export interface AppKey {
  id: string;
  name: string;
  /** Leading characters of the key, to tell keys apart */
  hint: string;
  /** Unix seconds */
  created: number;
  expires: number | null;
  expired: boolean;
  paused: boolean;
  last_used: number | null;
  rpm_limit: number | null;
  requests_today: number;
}

/**
 * How the OpenAI-compatible endpoint authorizes requests right now:
 * - `open`: no keys and no internal upstream key, so anyone may call it
 * - `upstream_only`: no app keys; external clients can't call it until one exists
 * - `keys`: a valid app key is required
 * - `fail_closed`: the key store can't be read; app keys are required but
 *   none can be checked until it's fixed or a new key is created
 */
export type AppKeyAuthMode = "open" | "upstream_only" | "keys" | "fail_closed";

export interface AppKeysResponse {
  keys: AppKey[];
  auth_mode: AppKeyAuthMode;
  /** Whether the separate LiteLLM gateway (its own master key) is enabled */
  litellm_enabled: boolean;
  gateway_port: number;
}

export interface CreateAppKeyPayload {
  name: string;
  expires_in_days?: number | null;
  rpm_limit?: number | null;
}

export interface CreateAppKeyResponse {
  key: AppKey;
  /** The full key; returned once, at creation, and never again */
  secret: string;
}

export interface UpdateAppKeyPayload {
  name?: string;
  paused?: boolean;
  rpm_limit?: number | null;
}

export const APP_KEYS_QUERY_KEY = ["app-keys"] as const;

export async function listAppKeys(): Promise<AppKeysResponse> {
  const { data } = await axios.get<AppKeysResponse>(APP_KEYS_URL);
  return data;
}

export async function createAppKey(
  payload: CreateAppKeyPayload
): Promise<CreateAppKeyResponse> {
  const { data } = await axios.post<CreateAppKeyResponse>(
    APP_KEYS_URL,
    payload
  );
  return data;
}

export async function updateAppKey(
  id: string,
  payload: UpdateAppKeyPayload
): Promise<AppKey> {
  const { data } = await axios.patch<{ key: AppKey }>(
    `${APP_KEYS_URL}${encodeURIComponent(id)}/`,
    payload
  );
  return data.key;
}

export async function revokeAppKey(id: string): Promise<void> {
  await axios.delete(`${APP_KEYS_URL}${encodeURIComponent(id)}/`);
}
