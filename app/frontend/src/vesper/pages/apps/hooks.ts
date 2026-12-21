// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useCallback, useEffect, useState } from "react";
import {
  fetchCodingAgentsInfo,
  fetchEmbeddingModels,
  fetchImageModels,
  fetchSttModels,
  fetchTtsModels,
  type CodingAgentsInfo,
  type DeployedModelSummary,
} from "@/src/api/modelsDeployedApis";
import {
  fetchMarketplaceApps,
  type MarketplaceApp,
} from "@/src/api/marketplaceApis";
import { POLL_INTERVAL_MS } from "./constants";

/**
 * The marketplace: its apps, the model gateway, and the deployed models an app
 * can be wired to. Polled, since apps pull, start and stop in the background.
 *
 * Only the marketplace itself is required; a gateway or model list that
 * can't be fetched just leaves its part of the page empty.
 */
export function useMarketplace() {
  const [apps, setApps] = useState<MarketplaceApp[]>([]);
  const [gateway, setGateway] = useState<CodingAgentsInfo | null>(null);
  const [gatewayConfigured, setGatewayConfigured] = useState(true);
  const [embeddingModels, setEmbeddingModels] = useState<
    DeployedModelSummary[]
  >([]);
  const [sttModels, setSttModels] = useState<DeployedModelSummary[]>([]);
  const [ttsModels, setTtsModels] = useState<DeployedModelSummary[]>([]);
  const [imageModels, setImageModels] = useState<DeployedModelSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const [marketplace, gatewayInfo, embeddings, stt, tts, images] =
      await Promise.all([
        fetchMarketplaceApps(),
        fetchCodingAgentsInfo().catch(() => null),
        fetchEmbeddingModels().catch(() => []),
        fetchSttModels().catch(() => []),
        fetchTtsModels().catch(() => []),
        fetchImageModels().catch(() => []),
      ]);
    setApps(marketplace.apps);
    setGatewayConfigured(marketplace.gateway_configured);
    if (gatewayInfo) setGateway(gatewayInfo);
    setEmbeddingModels(embeddings);
    setSttModels(stt);
    setTtsModels(tts);
    setImageModels(images);
  }, []);

  useEffect(() => {
    let cancelled = false;
    const poll = async () => {
      try {
        await load();
        if (!cancelled) setError(null);
      } catch {
        if (!cancelled)
          setError("Could not reach the TT-Studio backend to load apps.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    void poll();
    const id = setInterval(poll, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [load]);

  return {
    apps,
    gateway,
    gatewayConfigured,
    embeddingModels,
    sttModels,
    ttsModels,
    imageModels,
    loading,
    error,
    reload: load,
  };
}
