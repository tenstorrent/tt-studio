// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2027 Tenstorrent AI ULC

import type { BrowserContext, Page } from "@playwright/test";

const json = (body: unknown) => ({
  status: 200,
  contentType: "application/json",
  body: JSON.stringify(body),
});

const settingField = { set: false, masked: null, value: null, source: null };

// `vite preview` has no backend proxy, so every relative API call would 404.
// Intercept them in the browser context instead: the liveness probe gets a 200
// (this also keeps the suite green once the backend-health gate lands, which
// replaces the whole app with a disconnect overlay after two failed /up/ polls)
// and the REST endpoints get an empty-but-valid JSON body.
export async function mockBackend(page: Page | BrowserContext): Promise<void> {
  await page.route("**/up/", (route) =>
    route.fulfill({ status: 200, contentType: "text/html", body: "" })
  );
  await page.route(
    /\/(docker|models|board|logs|collections|app|vector-db)-api\//,
    (route) => route.fulfill(json([]))
  );
  // Endpoints whose consumers require a specific object shape rather than a
  // bare array (a mismatch throws during render). Most of these are read by
  // the app layout on every page. Registered after the generic handler:
  // Playwright matches routes in reverse registration order, so these take
  // precedence.
  // The marketplace answers with an object, not an array.
  await page.route("**/models-api/marketplace/apps/**", (route) =>
    route.fulfill(
      json({
        gateway_configured: true,
        apps: [
          {
            id: "open-webui",
            name: "Open WebUI",
            tagline: "Chat with your deployed models",
            category: "Chat",
            kind: "container",
            docs_url: "https://example.com/open-webui",
            first_run_note: null,
            status: "not_installed",
            embedding_choice: true,
            stt_choice: true,
            tts_choice: true,
            image_choice: true,
          },
          {
            id: "cline",
            name: "Cline",
            tagline: "A coding agent for your editor",
            category: "Code",
            kind: "guide",
            docs_url: "https://example.com/cline",
            first_run_note: null,
            status: "guide",
          },
        ],
      })
    )
  );
  await page.route("**/docker-api/deployment-history/**", (route) =>
    route.fulfill(json({ status: "success", deployments: [], count: 0 }))
  );
  await page.route("**/docker-api/deployments/**", (route) =>
    route.fulfill(json({}))
  );
  await page.route("**/docker-api/chip-status/**", (route) =>
    route.fulfill(
      json({ board_type: "unknown", total_slots: 0, slots: [], cards: [] })
    )
  );
  await page.route("**/board-api/device-state/**", (route) =>
    route.fulfill(
      json({
        state: "NOT_PRESENT",
        board_type: "unknown",
        board_name: "unknown",
        devices: [],
        last_updated: "",
        reset_suggested: false,
      })
    )
  );
  await page.route("**/board-api/footer-data/**", (route) =>
    route.fulfill(json({ cpuUsage: 0, memoryUsage: 0, memoryTotal: "0 GB" }))
  );
  // A completed setup, so the first-run guard doesn't redirect to /welcome.
  await page.route("**/settings-api/", (route) =>
    route.fulfill(
      json({
        setup_complete: true,
        jwt_secret: { ...settingField, editable: false },
        tavily_api_key: { ...settingField, editable: true },
        hf_token: { ...settingField, editable: true },
        tts_api_key: { ...settingField, editable: false },
        artifact: {
          branch: null,
          version: null,
          editable: false,
          description: "",
        },
      })
    )
  );
  await page.route("**/settings-api/hf-check/", (route) =>
    route.fulfill(json({ ok: true, results: [] }))
  );
}

// The onboarding tour auto-starts on a first visit and its spotlight overlay
// swallows pointer events, so any test that clicks has to opt out. Marking the
// tour complete in localStorage before the app boots is the same switch a
// returning user trips. Purely-visual tests do not need this.
export async function suppressOnboardingTour(page: Page): Promise<void> {
  await page.addInitScript(() => {
    try {
      window.localStorage.setItem("tourCompleted:onboarding", "true");
    } catch {
      // Storage disabled; the tour will show and the caller will see why.
    }
  });
}

// Console noise that does not indicate a rendering failure. Uncaught page
// errors are never allowlisted.
const CONSOLE_ERROR_ALLOWLIST: RegExp[] = [
  /Failed to load resource/i, // mocked/absent backend resources
  /Download the React DevTools/i,
  /onnxruntime|wasm/i, // onnxruntime-web warnings on media pages
  /WebSocket/i, // ws-api endpoints are not mocked
  /Failed to fetch/i, // components logging their own fetch failures
  /NetworkError|net::ERR/i,
];

export function collectPageErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (error) => {
    errors.push(`Uncaught page error: ${error.message}`);
  });
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    const text = message.text();
    if (CONSOLE_ERROR_ALLOWLIST.some((pattern) => pattern.test(text))) return;
    errors.push(`Console error: ${text}`);
  });
  return errors;
}
