// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { test, expect, type Page } from "@playwright/test";
import { mockBackend, collectPageErrors } from "./helpers";

const FACTS = {
  exists: true,
  gated: false,
  has_access: true,
  access_status: "granted",
  size_bytes: 114_000_000_000,
  pipeline_tag: "image-text-to-text",
  license: "apache-2.0",
  error: null,
};

function bundle(repo: string, extra: Record<string, unknown> = {}) {
  return {
    repo,
    url: `https://huggingface.co/${repo}`,
    boards: [],
    linked: true,
    verified: false,
    fits: null,
    serve_command: `tt serve ${repo}`,
    ...extra,
  };
}

async function openLookup(page: Page, lookup: Record<string, unknown>) {
  await page.addInitScript(() => {
    window.localStorage.setItem("tourCompleted:onboarding", "true");
    window.localStorage.setItem("tourCompleted:deploy-model", "true");
  });
  await mockBackend(page);
  await page.route("**/.cleanup-pending", (route) =>
    route.fulfill({ status: 404, body: "" })
  );
  await page.route("**/docker-api/hf-lookup/**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(lookup),
    })
  );
  await page.goto("/models-deployed");
  await page.getByRole("button", { name: "From Hugging Face" }).click();
  await page
    .getByRole("textbox", { name: "Hugging Face link or owner/name" })
    .fill("https://huggingface.co/Qwen/Qwen4-35B-A3B");
  await page.getByRole("button", { name: "Look up" }).click();
}

test("a model only community builds serve lists them with tt serve", async ({
  page,
}) => {
  const errors = collectPageErrors(page);
  await openLookup(page, {
    repo: "Qwen/Qwen4-35B-A3B",
    hf_url: "https://huggingface.co/Qwen/Qwen4-35B-A3B",
    matches: [],
    catalog_error: null,
    hf: FACTS,
    elsewhere: {
      tt_cli_available: true,
      tt_cli: [],
      community_error: null,
      community: [
        bundle("tt-hous/qwen4-35b-a3b-p150-regen", {
          boards: ["p150"],
          fits: false,
        }),
        bundle("sunandbean/qwen4-35b-a3b-p100a", { linked: false }),
      ],
    },
  });

  await expect(
    page.getByText("TT-Studio can't deploy this model yet, but there are")
  ).toBeVisible();
  await expect(page.getByText("isn't among them yet")).toHaveCount(0);
  await expect(
    page.getByText("Other ways to run it", { exact: true })
  ).toBeVisible();
  await expect(
    page.getByText("tt serve tt-hous/qwen4-35b-a3b-p150-regen")
  ).toBeVisible();
  await expect(page.getByText("Needs p150")).toBeVisible();
  await expect(
    page.getByText("Not verified by Tenstorrent").first()
  ).toBeVisible();
  await expect(page.getByText("Named like this model")).toHaveCount(1);
  await expect(
    page.getByRole("button", {
      name: "Copy tt serve sunandbean/qwen4-35b-a3b-p100a",
    })
  ).toBeVisible();
  expect(errors).toEqual([]);
});

test("a model in tt-cli's newer catalog says tt-cli serves it", async ({
  page,
}) => {
  await openLookup(page, {
    repo: "Qwen/Qwen4-35B-A3B",
    hf_url: "https://huggingface.co/Qwen/Qwen4-35B-A3B",
    matches: [],
    catalog_error: null,
    hf: FACTS,
    elsewhere: {
      tt_cli_available: false,
      tt_cli: [
        {
          name: "Qwen4-35B-A3B",
          boards: ["p300x2", "p150x4"],
          status: "FUNCTIONAL",
          fits: true,
          serve_command: "tt serve Qwen4-35B-A3B",
        },
      ],
      community_error: null,
      community: [],
    },
  });

  await expect(page.getByText("tt-cli catalog")).toBeVisible();
  await expect(page.getByText("Functional")).toBeVisible();
  await expect(page.getByText("Runs on this board")).toBeVisible();
  await expect(page.getByText("tt serve Qwen4-35B-A3B")).toBeVisible();
  await expect(page.getByRole("link", { name: "tt-cli" })).toHaveAttribute(
    "href",
    "https://github.com/tenstorrent/tt-cli"
  );
});

test("an older backend without elsewhere keeps the old answer", async ({
  page,
}) => {
  await openLookup(page, {
    repo: "Qwen/Qwen4-35B-A3B",
    hf_url: "https://huggingface.co/Qwen/Qwen4-35B-A3B",
    matches: [],
    catalog_error: null,
    hf: FACTS,
  });

  await expect(page.getByText("isn't among them yet")).toBeVisible();
  await expect(
    page.getByText("Other ways to run it", { exact: true })
  ).toHaveCount(0);
});

test("a long serve command wraps inside its card", async ({ page }) => {
  const repo =
    "some-very-long-organisation-name/qwen4-35b-a3b-blackhole-p300x2-regen-with-a-long-suffix";
  await openLookup(page, {
    repo: "Qwen/Qwen4-35B-A3B",
    hf_url: "https://huggingface.co/Qwen/Qwen4-35B-A3B",
    matches: [],
    catalog_error: null,
    hf: FACTS,
    elsewhere: {
      tt_cli_available: null,
      tt_cli: [],
      community_error: null,
      community: [bundle(repo)],
    },
  });

  const card = page
    .getByRole("listitem")
    .filter({ hasText: `tt serve ${repo}` });
  await expect(card).toBeVisible();
  const cardBox = (await card.boundingBox())!;
  for (const part of [
    card.locator("code"),
    card.getByRole("button", { name: `Copy tt serve ${repo}` }),
    card.getByRole("link", { name: repo }),
  ]) {
    const box = (await part.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(cardBox.x);
    expect(box.x + box.width).toBeLessThanOrEqual(cardBox.x + cardBox.width);
  }
  // couldn't tell whether tt-cli is installed: no claim either way
  await expect(page.getByText("isn't installed")).toHaveCount(0);
  await expect(page.getByText("is installed on this machine")).toHaveCount(0);
});
