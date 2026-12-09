// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { test, expect, type Page } from "@playwright/test";
import { mockBackend, collectPageErrors } from "./helpers";

const FAVORITES_KEY = "tt-studio.catalog-favorites.v1";

function row(id: string, name: string, hf: string, extra = {}) {
  return {
    id,
    name,
    is_compatible: true,
    compatible_boards: ["P300x2"],
    model_type: "chat",
    display_model_type: "LLM",
    current_board: "P300x2",
    status: "COMPLETE",
    chips_required: 1,
    hf_model_id: hf,
    source: "inference_server",
    param_count: 8,
    tool_calling: true,
    reasoning: false,
    ...extra,
  };
}

const LLAMA_8B = row(
  "id_tt-metal-Llama-3.1-8B-Instruct-v0.16.0",
  "Llama-3.1-8B-Instruct",
  "meta-llama/Llama-3.1-8B-Instruct"
);
const QWEN = row(
  "id_tt-metal-Qwen3-32B-v0.16.0",
  "Qwen3-32B",
  "Qwen/Qwen3-32B",
  { param_count: 32 }
);
const EMBED = row(
  "id_tt-metal-Qwen3-Embedding-0.6B-v0.16.0",
  "Qwen3-Embedding-0.6B",
  "Qwen/Qwen3-Embedding-0.6B",
  { param_count: 0, tool_calling: false, model_type: "embedding" }
);

async function openCatalog(page: Page, stored?: string[]) {
  await page.addInitScript(
    ([key, value]) => {
      window.localStorage.setItem("tourCompleted:onboarding", "true");
      window.localStorage.setItem("tourCompleted:deploy-model", "true");
      if (value) window.localStorage.setItem(key, value);
    },
    [FAVORITES_KEY, stored ? JSON.stringify(stored) : ""] as const
  );
  await mockBackend(page);
  await page.route("**/.cleanup-pending", (route) =>
    route.fulfill({ status: 404, body: "" })
  );
  await page.route("**/docker-api/get_containers/", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([LLAMA_8B, QWEN, EMBED]),
    })
  );
  await page.goto("/models-deployed");
  await expect(cardNamed(page, "Qwen3-32B")).toBeVisible();
}

function cardNamed(page: Page, name: string) {
  return page.locator("li").filter({
    has: page.getByText(name, { exact: true }),
  });
}

async function search(page: Page, text: string) {
  await page.getByRole("searchbox", { name: "Search models" }).fill(text);
}

test("search ignores punctuation but doesn't run numbers together", async ({
  page,
}) => {
  const errors = collectPageErrors(page);
  await openCatalog(page);
  const llama = cardNamed(page, "Llama-3.1-8B-Instruct");

  for (const query of ["llama3", "llama-3.1", "llama 3.1 8b", "3.1-8b"]) {
    await search(page, query);
    await expect(llama, query).toBeVisible();
  }
  // "1" of 3.1 and "8B" are separate numbers in the name
  await search(page, "18b");
  await expect(llama).toHaveCount(0);
  // a word can't straddle the name and the repo
  await search(page, "instructmeta");
  await expect(llama).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("a star saved before a catalog update still shows", async ({ page }) => {
  // starred when this model was v0.15.0; the catalog now lists v0.16.0
  await openCatalog(page, ["id_tt-metal-Llama-3.1-8B-Instruct-v0.15.0"]);
  await expect(
    page.getByRole("button", {
      name: "Remove Llama-3.1-8B-Instruct from favorites",
    })
  ).toBeVisible();
  await expect(page.getByText("Favorites (1)")).toBeVisible();
});

test("a full favorites list drops stars for models no longer listed", async ({
  page,
}) => {
  const stale = Array.from(
    { length: 200 },
    (_, i) => `id_tt-metal-Gone-${i}-v0.1.0`
  );
  await openCatalog(page, ["id_tt-metal-Qwen3-32B-v0.16.0", ...stale]);
  await page
    .getByRole("button", { name: "Add Llama-3.1-8B-Instruct to favorites" })
    .click();
  const stored = await page.evaluate(
    (key) => JSON.parse(window.localStorage.getItem(key) ?? "[]"),
    FAVORITES_KEY
  );
  expect(stored).toEqual([
    "id_tt-metal-Llama-3.1-8B-Instruct",
    "id_tt-metal-Qwen3-32B",
  ]);
});

test("a model under a billion parameters is tagged <1B", async ({ page }) => {
  await openCatalog(page);
  await expect(
    cardNamed(page, "Qwen3-Embedding-0.6B").getByText("<1B")
  ).toBeVisible();
  await expect(
    cardNamed(page, "Qwen3-32B").getByText("32B", { exact: true })
  ).toBeVisible();
});
