// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { useMemo, useState } from "react";
import axios from "axios";
import { Admonition } from "@tenstorrent/vesper/admonition";
import { Skeleton } from "@tenstorrent/vesper/skeleton";
import { addToast } from "@tenstorrent/vesper/toast";
import { Typography } from "@tenstorrent/vesper/typography";
import {
  launchMarketplaceApp,
  stopMarketplaceApp,
  type MarketplaceApp,
} from "@/src/api/marketplaceApis";
import { GUIDE_BUILDERS, type Guide } from "@/src/lib/marketplaceGuides";
import { AppCard } from "./components/app-card";
import { CategoryFilter } from "./components/category-filter";
import { GatewayPanel } from "./components/gateway-panel";
import { GuideModal } from "./components/guide-modal";
import {
  NoChatModelNotice,
  UnusableModelsNotice,
} from "./components/model-notices";
import {
  ALL_CATEGORIES,
  COMPANIONS,
  NATIVE_CHOICE,
  PLACEHOLDER_MODEL,
  type CompanionChoices,
  type CompanionKind,
} from "./constants";
import { useMarketplace } from "./hooks";

const CARD_GRID =
  "grid grid-cols-[repeat(auto-fill,minmax(19rem,1fr))] gap-vesper-6";

/** Where an app's own page is, as this browser reaches the TT-Studio machine. */
const appUrl = (app: MarketplaceApp) => {
  const scheme = window.location.protocol === "https:" ? "https" : "http";
  return `${scheme}://${window.location.hostname}:${app.host_port}${app.open_path ?? "/"}`;
};

export default function AppsPage() {
  const {
    apps,
    gateway,
    gatewayConfigured,
    embeddingModels,
    sttModels,
    ttsModels,
    imageModels,
    loading,
    error,
    reload,
  } = useMarketplace();

  const [selectedModel, setSelectedModel] = useState<string | null>(null);
  const [guideApp, setGuideApp] = useState<MarketplaceApp | null>(null);
  const [activeCategory, setActiveCategory] = useState(ALL_CATEGORIES);
  // Per-app model choices, keyed by app id, for the pickers shown before
  // launch. An app with no entry uses its own native model.
  const [choices, setChoices] = useState<Record<string, CompanionChoices>>({});
  // Apps with a launch/stop request in flight, so buttons can't be double-fired.
  const [pending, setPending] = useState<Record<string, boolean>>({});

  // Host- and protocol-aware so port-forwarded / remote / HTTPS access works.
  const { openaiBase, anthropicBase } = useMemo(() => {
    const scheme = window.location.protocol === "https:" ? "https" : "http";
    const origin = `${scheme}://${window.location.hostname}:${gateway?.gateway_port ?? 4000}`;
    return {
      openaiBase: `${origin}${gateway?.openai_base_path ?? "/v1"}`,
      anthropicBase: origin,
    };
  }, [gateway]);

  const models = useMemo(() => gateway?.models ?? [], [gateway]);
  const modelNames = useMemo(() => models.map((m) => m.name), [models]);
  // Deployed chat models the apps here cannot drive. They are still deployed, so
  // they decide between "nothing to talk to" and "something to talk to, once you
  // relaunch it": two different messages.
  const unavailable = useMemo(() => gateway?.unavailable ?? [], [gateway]);
  const activeModel =
    selectedModel && modelNames.includes(selectedModel)
      ? selectedModel
      : (modelNames[0] ?? PLACEHOLDER_MODEL);

  // Filter chips, in the order categories first appear in the registry so the
  // backend keeps control of ordering.
  const categoryCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const app of apps) {
      counts.set(app.category, (counts.get(app.category) ?? 0) + 1);
    }
    return [...counts.entries()];
  }, [apps]);

  // A selected category that disappears (registry change) falls back to showing
  // everything rather than an empty grid.
  const visibleApps = useMemo(() => {
    if (activeCategory === ALL_CATEGORIES) return apps;
    const filtered = apps.filter((app) => app.category === activeCategory);
    return filtered.length ? filtered : apps;
  }, [apps, activeCategory]);

  const companionModels = {
    embedding: embeddingModels,
    stt: sttModels,
    tts: ttsModels,
    image: imageModels,
  };

  const runAction = async (
    app: MarketplaceApp,
    action: (id: string) => Promise<void>
  ) => {
    setPending((p) => ({ ...p, [app.id]: true }));
    try {
      await action(app.id);
      await reload();
    } catch (err) {
      const reason =
        axios.isAxiosError(err) && typeof err.response?.data?.error === "string"
          ? err.response.data.error
          : null;
      addToast({
        variant: "danger",
        content: reason ?? `Could not complete that action for ${app.name}.`,
      });
    } finally {
      setPending((p) => ({ ...p, [app.id]: false }));
    }
  };

  // The model each picker chose, or nothing for native (and for any kind the
  // app can't be wired to), which leaves the app on its own built-in one.
  const launchApp = (app: MarketplaceApp) => {
    const picked = Object.fromEntries(
      COMPANIONS.map(({ kind, flag }) => {
        const choice = choices[app.id]?.[kind] ?? NATIVE_CHOICE;
        return [
          kind,
          app[flag] && choice !== NATIVE_CHOICE ? choice : undefined,
        ];
      })
    ) as Record<CompanionKind, string | undefined>;
    return runAction(app, (id) =>
      launchMarketplaceApp(id, {
        embeddingModel: picked.embedding,
        sttModel: picked.stt,
        ttsModel: picked.tts,
        imageModel: picked.image,
      })
    );
  };

  const guide: Guide | null = useMemo(() => {
    if (!guideApp) return null;
    const builder = GUIDE_BUILDERS[guideApp.id];
    if (!builder) return null;
    return builder({
      openaiBase,
      anthropicBase,
      apiKey: gateway?.master_key || "<your-api-key>",
      models: models.length ? models : [{ name: PLACEHOLDER_MODEL }],
      activeModel,
      docsUrl: guideApp.docs_url,
      pageUrl: guideApp.host_port ? appUrl(guideApp) : null,
    });
  }, [guideApp, openaiBase, anthropicBase, gateway, models, activeModel]);

  return (
    <div className="min-h-full p-vesper-10 text-left">
      <div className="w-full max-w-7xl mx-auto flex flex-col gap-vesper-8">
        <header className="flex flex-col gap-vesper-2">
          <Typography
            as="h2"
            variant="heading-md"
            className="text-vesper-text-primary"
          >
            Apps Marketplace
          </Typography>
          <Typography variant="copy-md" className="text-vesper-text-secondary">
            Launch companion apps against your deployed models, or set up ones
            you already have installed.
          </Typography>
        </header>

        {loading && (
          <div
            role="status"
            aria-label="Loading apps"
            className="flex flex-col gap-vesper-8"
          >
            <Skeleton width="100%" height={248} className="rounded-vesper-2" />
            <div className={CARD_GRID}>
              {Array.from({ length: 6 }).map((_, i) => (
                <Skeleton
                  key={i}
                  width="100%"
                  height={196}
                  className="rounded-vesper-2"
                />
              ))}
            </div>
          </div>
        )}

        {error && (
          <Admonition variant="danger" subtle role="alert">
            {error}
          </Admonition>
        )}

        {!loading && !error && (
          <>
            <GatewayPanel
              openaiBase={openaiBase}
              apiKey={gateway?.master_key || ""}
              configured={gatewayConfigured}
              models={modelNames}
              activeModel={activeModel}
              onSelectModel={setSelectedModel}
            />

            {modelNames.length === 0 && unavailable.length > 0 && (
              <UnusableModelsNotice unavailable={unavailable} />
            )}

            {modelNames.length === 0 && unavailable.length === 0 && (
              <NoChatModelNotice />
            )}

            <CategoryFilter
              categories={categoryCounts}
              total={apps.length}
              active={activeCategory}
              onSelect={setActiveCategory}
            />

            <ul className={CARD_GRID}>
              {visibleApps.map((app) => (
                <li key={app.id}>
                  <AppCard
                    app={app}
                    disabled={!!pending[app.id] || !gatewayConfigured}
                    url={app.host_port ? appUrl(app) : null}
                    models={companionModels}
                    choices={choices[app.id] ?? {}}
                    onChoiceChange={(kind, value) =>
                      setChoices((c) => ({
                        ...c,
                        [app.id]: { ...c[app.id], [kind]: value },
                      }))
                    }
                    onLaunch={() => void launchApp(app)}
                    onStop={() => void runAction(app, stopMarketplaceApp)}
                    onConnect={() => setGuideApp(app)}
                  />
                </li>
              ))}
            </ul>
          </>
        )}
      </div>

      <GuideModal
        app={guideApp}
        guide={guide}
        onClose={() => setGuideApp(null)}
      />
    </div>
  );
}
