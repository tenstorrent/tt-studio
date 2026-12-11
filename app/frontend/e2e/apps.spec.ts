// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { test, expect, type Page, type Route } from "@playwright/test";
import { mockBackend, collectPageErrors } from "./helpers";

const json = (body: unknown, status = 200) => ({
  status,
  contentType: "application/json",
  body: JSON.stringify(body),
});

const GB = 1024 ** 3;

const baseApp = {
  first_run_note: null,
  docs_url: "https://example.com/docs",
};

const APPS = [
  {
    ...baseApp,
    id: "open-webui",
    name: "Open WebUI",
    tagline: "A friendly chat front end for your deployed models.",
    category: "Chat",
    kind: "container",
    status: "not_installed",
    embedding_choice: true,
    stt_choice: true,
    tts_choice: true,
  },
  {
    ...baseApp,
    id: "anything-llm",
    name: "AnythingLLM",
    tagline: "Chat with your documents.",
    category: "Chat",
    kind: "container",
    status: "running",
    host_port: 3001,
    open_path: "/home",
    first_run_note: "First launch asks you to create an admin account.",
    connection: {
      base_url: "http://tt-studio-litellm:4000/v1",
      api_key: "sk-test-key",
      model: "Llama-3.1-8B-Instruct",
    },
  },
  {
    ...baseApp,
    id: "opencode",
    name: "OpenCode",
    tagline: "A terminal coding agent.",
    category: "Code",
    kind: "guide",
    status: "guide",
  },
  {
    ...baseApp,
    id: "claude-code",
    name: "Claude Code",
    tagline: "Anthropic's CLI, pointed at the gateway.",
    category: "Code",
    kind: "guide",
    status: "guide",
  },
  {
    ...baseApp,
    id: "dify",
    name: "Dify",
    tagline: "Build agent workflows.",
    category: "Automation",
    kind: "container",
    status: "pulling",
    message: "Pulling the Dify images",
    progress: { downloaded_bytes: 2 * GB, total_bytes: 4 * GB },
  },
  {
    ...baseApp,
    id: "openclaw",
    name: "OpenClaw",
    tagline: "An always-on assistant.",
    category: "Automation",
    kind: "container",
    status: "error",
    message: "The container exited with code 1",
  },
  {
    ...baseApp,
    id: "ragflow",
    name: "RAGFlow",
    tagline: "Retrieval over your own documents.",
    category: "Search",
    kind: "container",
    status: "not_installed",
    blocked_reason: "Needs an embedding model deployed first.",
  },
];

const GATEWAY = {
  litellm_enabled: true,
  health: "healthy",
  gateway_port: 4000,
  openai_base_path: "/v1",
  master_key: "sk-gateway-master",
  models: [
    { name: "Llama-3.1-8B-Instruct", type: "chat" },
    { name: "Qwen3-32B", type: "chat" },
  ],
  unavailable: [],
};

// What /models-api/deployed/ returns: container id -> deployment, of which the
// pickers keep the healthy ones of the type they are for.
const deployed = (id: string, name: string, hf: string, type: string) => [
  id,
  { model_impl: { model_name: name, hf_model_id: hf, model_type: type } },
];
const DEPLOYED = Object.fromEntries([
  deployed("emb-1", "bge-large", "BAAI/bge-large-en-v1.5", "EMBEDDING"),
  deployed(
    "stt-1",
    "whisper-large",
    "openai/whisper-large-v3",
    "SPEECH_RECOGNITION"
  ),
  deployed("tts-1", "speecht5", "microsoft/speecht5_tts", "TTS"),
]);

interface Calls {
  launches: { id: string; body: Record<string, unknown> }[];
  stops: string[];
}

interface MarketplaceOptions {
  apps?: unknown[];
  gateway?: unknown;
  gatewayConfigured?: boolean;
  deployedModels?: unknown;
  /** Fail the marketplace request instead of answering it */
  fail?: boolean;
}

/**
 * The marketplace and the endpoints the page reads next to it. Registered after
 * mockBackend, so these take precedence over its empty-array fallback.
 */
async function mockMarketplace(
  page: Page,
  options: MarketplaceOptions = {}
): Promise<Calls> {
  const calls: Calls = { launches: [], stops: [] };
  const {
    apps = APPS,
    gateway = GATEWAY,
    gatewayConfigured = true,
    deployedModels = DEPLOYED,
    fail = false,
  } = options;

  await page.route("**/models-api/deployed/**", (route) =>
    route.fulfill(json(deployedModels))
  );
  // a 200 here is what makes a deployed model count as healthy
  await page.route("**/models-api/health/**", (route) =>
    route.fulfill({ status: 200, contentType: "text/plain", body: "" })
  );
  await page.route("**/models-api/coding-agents/**", (route) =>
    route.fulfill(json(gateway))
  );
  await page.route("**/models-api/marketplace/apps/**", (route: Route) => {
    const request = route.request();
    const action = /apps\/([^/]+)\/(launch|stop)\/$/.exec(request.url());
    if (request.method() === "POST" && action) {
      const [, id, verb] = action;
      if (verb === "launch") {
        calls.launches.push({ id, body: request.postDataJSON() ?? {} });
      } else {
        calls.stops.push(id);
      }
      return route.fulfill(json({}));
    }
    if (fail) return route.fulfill(json({ error: "boom" }, 500));
    return route.fulfill(json({ gateway_configured: gatewayConfigured, apps }));
  });
  return calls;
}

async function openApps(page: Page, options?: MarketplaceOptions) {
  const errors = collectPageErrors(page);
  await mockBackend(page);
  const calls = await mockMarketplace(page, options);
  await page.goto("/apps");
  await expect(
    page.getByRole("heading", { name: "Apps Marketplace" })
  ).toBeVisible();
  return { calls, errors };
}

const card = (page: Page, name: string) =>
  page.getByRole("listitem").filter({
    has: page.getByRole("heading", { name, exact: true }),
  });

test.describe("apps marketplace", () => {
  test("renders the gateway and a card per app", async ({ page }) => {
    const { errors } = await openApps(page);

    // the gateway the apps talk to
    await expect(
      page.getByRole("region", { name: "Model gateway" })
    ).toBeVisible();
    await expect(
      page.getByRole("textbox", { name: "Base URL (OpenAI)" })
    ).toHaveValue("http://localhost:4000/v1");
    await expect(page.getByRole("textbox", { name: "API Key" })).toHaveValue(
      "sk-gateway-master"
    );
    await expect(
      page.getByRole("button", { name: "Llama-3.1-8B-Instruct" })
    ).toHaveAttribute("aria-pressed", "true");
    await expect(
      page.getByRole("button", { name: "Qwen3-32B" })
    ).toHaveAttribute("aria-pressed", "false");

    // every app, with its status
    for (const app of APPS) {
      await expect(
        page.getByRole("heading", { name: app.name, exact: true })
      ).toBeVisible();
    }
    await expect(
      card(page, "Open WebUI").getByText("Not installed")
    ).toBeVisible();
    await expect(
      card(page, "AnythingLLM").getByText("Running", { exact: true })
    ).toBeVisible();
    await expect(card(page, "OpenCode").getByText("Setup guide")).toBeVisible();
    await expect(card(page, "Dify").getByText("Downloading")).toBeVisible();
    await expect(card(page, "OpenClaw").getByText("Error")).toBeVisible();

    // no warning when a chat model is deployed
    await expect(page.getByText("No chat model is deployed")).toHaveCount(0);
    await expect(page.getByText("Gateway not configured")).toHaveCount(0);

    expect(errors.filter((e) => e.startsWith("Uncaught page error"))).toEqual(
      []
    );
  });

  test("the category filter narrows the grid and counts each category", async ({
    page,
  }) => {
    await openApps(page);

    const filter = page.getByRole("group", { name: "Filter apps by category" });
    await expect(
      filter.getByRole("button", { name: /^All\s*7$/ })
    ).toHaveAttribute("aria-pressed", "true");
    await expect(
      filter.getByRole("button", { name: /^Chat\s*2$/ })
    ).toBeVisible();
    await expect(
      filter.getByRole("button", { name: /^Code\s*2$/ })
    ).toBeVisible();

    await filter.getByRole("button", { name: /^Code/ }).click();
    await expect(filter.getByRole("button", { name: /^Code/ })).toHaveAttribute(
      "aria-pressed",
      "true"
    );
    await expect(
      page.getByRole("heading", { name: "OpenCode", exact: true })
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Claude Code", exact: true })
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Open WebUI", exact: true })
    ).toHaveCount(0);
    await expect(
      page.getByRole("heading", { level: 3, name: "Dify" })
    ).toHaveCount(0);

    await filter.getByRole("button", { name: /^All/ }).click();
    await expect(
      page.getByRole("heading", { name: "Open WebUI", exact: true })
    ).toBeVisible();
  });

  test("launch offers the deployed models and sends the chosen ones", async ({
    page,
  }) => {
    const { calls } = await openApps(page);
    const webui = card(page, "Open WebUI");

    // one picker per companion the app can use and a model is deployed for;
    // none for image generation (the app has no image choice, no model either)
    await expect(webui.getByRole("combobox")).toHaveCount(3);
    await expect(
      webui.getByRole("combobox", { name: "Embedding model" })
    ).toContainText("Native (built-in embedder)");

    await webui.getByRole("combobox", { name: "Embedding model" }).click();
    await page.getByRole("option", { name: "bge-large" }).click();
    await webui.getByRole("combobox", { name: "Text-to-speech model" }).click();
    await page.getByRole("option", { name: "speecht5" }).click();

    await webui.getByRole("button", { name: "Launch" }).click();

    await expect.poll(() => calls.launches.length).toBe(1);
    // the speech-to-text picker was left on native, so no model is sent for it
    expect(calls.launches[0]).toEqual({
      id: "open-webui",
      body: {
        embedding_model: "BAAI/bge-large-en-v1.5",
        tts_model: "microsoft/speecht5_tts",
      },
    });
  });

  test("launching with the native choices sends no model", async ({ page }) => {
    const { calls } = await openApps(page);

    await card(page, "Open WebUI")
      .getByRole("button", { name: "Launch" })
      .click();

    await expect.poll(() => calls.launches.length).toBe(1);
    expect(calls.launches[0]).toEqual({ id: "open-webui", body: {} });
  });

  test("pickers are left out when nothing is deployed for them", async ({
    page,
  }) => {
    await openApps(page, { deployedModels: {} });

    const webui = card(page, "Open WebUI");
    await expect(webui.getByRole("button", { name: "Launch" })).toBeVisible();
    await expect(webui.getByRole("combobox")).toHaveCount(0);
  });

  test("a launch the backend refuses is reported", async ({ page }) => {
    await openApps(page);
    await page.route("**/models-api/marketplace/apps/*/launch/", (route) =>
      route.fulfill(json({ error: "Port 3000 is already in use" }, 409))
    );

    await card(page, "Open WebUI")
      .getByRole("button", { name: "Launch" })
      .click();

    // the toast, not the screen reader announcement that repeats it
    await expect(
      page.locator(".vesper-toast-children", {
        hasText: "Port 3000 is already in use",
      })
    ).toBeVisible();
  });

  test("a running app shows how to open it and what it was given", async ({
    page,
  }) => {
    await openApps(page);
    const running = card(page, "AnythingLLM");

    await expect(running.getByRole("link", { name: "Open" })).toHaveAttribute(
      "href",
      "http://localhost:3001/home"
    );
    await expect(
      running.getByText("First launch asks you to create an admin account.")
    ).toBeVisible();
    await expect(
      running.getByText("http://tt-studio-litellm:4000/v1")
    ).toBeVisible();
    await expect(running.getByText("sk-test-key")).toBeVisible();
    await expect(running.getByText("Llama-3.1-8B-Instruct")).toBeVisible();
    // a running app is stopped, not launched again, and has no pickers
    await expect(running.getByRole("button", { name: "Launch" })).toHaveCount(
      0
    );
    await expect(running.getByRole("combobox")).toHaveCount(0);
  });

  test("a running app the browser can't reach says how to forward its port", async ({
    page,
  }) => {
    // nothing listens on the app's port here, so the browser's probe fails
    await openApps(page);
    const running = card(page, "AnythingLLM");

    await expect(running.getByText("Port 3001 isn't reachable")).toBeVisible();
    await expect(
      running.getByText("ssh -L 3001:localhost:3001 <user>@<tt-studio-host>")
    ).toBeVisible();
  });

  test("a running app the browser can reach has no port warning", async ({
    page,
  }) => {
    await page.route("http://localhost:3001/**", (route) =>
      route.fulfill({ status: 200, contentType: "text/html", body: "ok" })
    );
    await openApps(page);
    const running = card(page, "AnythingLLM");

    await expect(running.getByRole("link", { name: "Open" })).toBeVisible();
    await expect(running.getByText("isn't reachable")).toHaveCount(0);
  });

  test("stop asks the backend to stop the app", async ({ page }) => {
    const { calls } = await openApps(page);

    await card(page, "AnythingLLM")
      .getByRole("button", { name: "Stop AnythingLLM" })
      .click();

    await expect.poll(() => calls.stops).toEqual(["anything-llm"]);
  });

  test("a pulling app shows its download progress and can't be launched", async ({
    page,
  }) => {
    await openApps(page);
    const pulling = card(page, "Dify");

    await expect(pulling.getByText("Pulling the Dify images")).toBeVisible();
    await expect(pulling.getByText("2.0 GB of 4.0 GB")).toBeVisible();
    await expect(
      pulling.getByRole("progressbar", { name: "Dify download progress" })
    ).toBeVisible();
    await expect(
      pulling.getByRole("button", { name: "Launch" })
    ).toBeDisabled();
  });

  test("a failed app shows why and can be retried", async ({ page }) => {
    const { calls } = await openApps(page);
    const failed = card(page, "OpenClaw");

    await expect(
      failed.getByText("The container exited with code 1")
    ).toBeVisible();
    await failed.getByRole("button", { name: "Retry" }).click();

    await expect
      .poll(() => calls.launches.map((l) => l.id))
      .toEqual(["openclaw"]);
  });

  test("a blocked app explains why it can't be launched", async ({ page }) => {
    await openApps(page);
    const blocked = card(page, "RAGFlow");

    await expect(
      blocked.getByText("Needs an embedding model deployed first.")
    ).toBeVisible();
    await expect(
      blocked.getByRole("button", { name: "Launch" })
    ).toBeDisabled();
  });

  test("Connect opens a setup guide built from the gateway", async ({
    page,
  }) => {
    await openApps(page);

    await card(page, "Claude Code")
      .getByRole("button", { name: "Connect" })
      .click();

    const dialog = page.getByRole("dialog", { name: /Connect Claude Code/ });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText("Quick setup")).toBeVisible();
    await expect(
      dialog.getByText(/ANTHROPIC_BASE_URL=http:\/\/localhost:4000/)
    ).toBeVisible();
    await expect(
      dialog.getByText(/ANTHROPIC_AUTH_TOKEN=sk-gateway-master/)
    ).toBeVisible();
    await expect(
      dialog.getByText(/ANTHROPIC_MODEL=Llama-3.1-8B-Instruct/)
    ).toBeVisible();
    await expect(
      dialog.getByRole("link", { name: /Claude Code documentation/ })
    ).toHaveAttribute("href", "https://example.com/docs");

    await dialog.getByRole("button", { name: "Close modal" }).click();
    await expect(dialog).toBeHidden();
  });

  test("the model picked in the gateway panel is the one guides use", async ({
    page,
  }) => {
    await openApps(page);

    await page.getByRole("button", { name: "Qwen3-32B" }).click();
    await expect(
      page.getByRole("button", { name: "Qwen3-32B" })
    ).toHaveAttribute("aria-pressed", "true");
    await card(page, "Claude Code")
      .getByRole("button", { name: "Connect" })
      .click();

    await expect(
      page.getByRole("dialog").getByText(/ANTHROPIC_MODEL=Qwen3-32B/)
    ).toBeVisible();
  });

  test("with no chat model deployed it says so and leads to deployments", async ({
    page,
  }) => {
    await openApps(page, { gateway: { ...GATEWAY, models: [] } });

    await expect(page.getByText("No chat model is deployed")).toBeVisible();
    await expect(page.getByText("your-model-name")).toBeVisible();

    await page.getByRole("button", { name: "Deploy a chat model" }).click();
    await expect(page).toHaveURL(/\/models-deployed$/);
  });

  test("a deployed model the apps can't drive is named, not called missing", async ({
    page,
  }) => {
    await openApps(page, {
      gateway: {
        ...GATEWAY,
        models: [],
        unavailable: [
          {
            name: "Llama-3.3-70B",
            type: "chat",
            reason: "tool_calling_disabled",
            relaunch_with: "--enable-auto-tool-choice",
          },
          {
            name: "Llama-3.3-70B-thinking",
            type: "chat",
            reason: "tool_calling_disabled",
            relaunch_with: "--enable-auto-tool-choice",
          },
        ],
      },
    });

    await expect(
      page.getByText("A deployed model cannot be used by apps yet")
    ).toBeVisible();
    await expect(
      page.getByText("Llama-3.3-70B", { exact: true })
    ).toBeVisible();
    await expect(page.getByText("--enable-auto-tool-choice")).toBeVisible();
    await expect(page.getByText("No chat model is deployed")).toHaveCount(0);
  });

  test("an unconfigured gateway is flagged and apps can't be launched", async ({
    page,
  }) => {
    await openApps(page, { gatewayConfigured: false });

    await expect(page.getByText("Gateway not configured.")).toBeVisible();
    await expect(page.getByText("LITELLM_MASTER_KEY")).toBeVisible();
    await expect(
      card(page, "Open WebUI").getByRole("button", { name: "Launch" })
    ).toBeDisabled();
    await expect(
      card(page, "AnythingLLM").getByRole("button", {
        name: "Stop AnythingLLM",
      })
    ).toBeDisabled();
  });

  test("an unreachable backend shows an error instead of the apps", async ({
    page,
  }) => {
    await openApps(page, { fail: true });

    await expect(
      page.getByText("Could not reach the TT-Studio backend to load apps.")
    ).toBeVisible();
    await expect(
      page.getByRole("region", { name: "Model gateway" })
    ).toHaveCount(0);
  });

  test("apps are re-read while the page is open", async ({ page }) => {
    const errors = collectPageErrors(page);
    await mockBackend(page);
    await mockMarketplace(page);
    let app: unknown = { ...APPS[0], status: "starting", message: "Starting" };
    // answered after the helper's route, so it wins
    await page.route("**/models-api/marketplace/apps/", (route) =>
      route.fulfill(json({ gateway_configured: true, apps: [app] }))
    );
    await page.goto("/apps");

    const webui = card(page, "Open WebUI");
    await expect(
      webui.getByText("Starting", { exact: true }).first()
    ).toBeVisible();

    app = { ...APPS[0], status: "running", host_port: 3000 };
    await expect(webui.getByText("Running", { exact: true })).toBeVisible({
      timeout: 15_000,
    });
    expect(errors.filter((e) => e.startsWith("Uncaught page error"))).toEqual(
      []
    );
  });

  // An app the user installs on the machine and that serves a page of its own:
  // a guide entry that names its port.
  const INSTALLED_APP = {
    ...baseApp,
    id: "a-service",
    name: "A Service",
    tagline: "Installed on the machine.",
    category: "Code",
    kind: "guide",
    status: "guide",
    docs_url: "https://example.com/a-service",
    host_port: 8644,
    open_path: "/",
  };

  test("an installed app whose page answers can be opened", async ({
    page,
  }) => {
    await page.route("http://localhost:8644/**", (route) =>
      route.fulfill({ status: 200, contentType: "text/html", body: "ok" })
    );
    await openApps(page, { apps: [INSTALLED_APP] });
    const installed = card(page, "A Service");

    await expect(installed.getByRole("link", { name: "Open" })).toHaveAttribute(
      "href",
      "http://localhost:8644/"
    );
    await expect(installed.getByText("Running", { exact: true })).toBeVisible();
    // its guide stays within reach, and nothing here is launched or stopped
    await expect(
      installed.getByRole("button", { name: "Set up" })
    ).toBeVisible();
    await expect(installed.getByRole("button", { name: "Launch" })).toHaveCount(
      0
    );
    await expect(installed.getByRole("button", { name: /Stop/ })).toHaveCount(
      0
    );
  });

  test("an installed app that isn't there yet offers only its guide", async ({
    page,
  }) => {
    // refused outright, so the result doesn't depend on what the machine
    // running the suite has on that port
    await page.route("http://localhost:8644/**", (route) =>
      route.abort("connectionrefused")
    );
    await openApps(page, { apps: [INSTALLED_APP] });
    const installed = card(page, "A Service");

    await expect(
      installed.getByText("Setup guide", { exact: true })
    ).toBeVisible();
    await expect(installed.getByRole("link", { name: "Open" })).toHaveCount(0);
    await expect(installed.getByText("isn't reachable")).toHaveCount(0);

    await expect(
      installed.getByRole("button", { name: "Set up" })
    ).toBeVisible();
  });

  test("a guide app with no page of its own keeps Connect and is never probed", async ({
    page,
  }) => {
    await openApps(page);
    const guide = card(page, "Claude Code");

    await expect(guide.getByRole("button", { name: "Connect" })).toBeVisible();
    await expect(guide.getByRole("link", { name: "Open" })).toHaveCount(0);
  });
});
