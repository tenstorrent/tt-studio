// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2027 Tenstorrent AI ULC

import { expect, test, type Page } from "@playwright/test";
import { mockBackend, suppressOnboardingTour } from "./helpers";

const collections = [
  { id: "1", name: "Guides" },
  { id: "2", name: "Reports" },
];

test.beforeEach(async ({ context, page }) => {
  // The setup link opens Knowledge Base in a separate tab.
  await mockBackend(context);
  await suppressOnboardingTour(page);
  await page.route("**/workflows-api/**", (route) =>
    route.fulfill({ json: [] })
  );
});

async function addRagNode(page: Page) {
  await page.goto("/workflows");
  await page
    .locator('[draggable="true"]')
    .filter({ hasText: "RAG Query" })
    .dragTo(page.locator(".react-flow__pane"), {
      targetPosition: { x: 280, y: 170 },
    });

  return {
    card: page.locator(".react-flow__node-rag_query").last(),
    select: page.getByRole("combobox", { name: "Collection", exact: true }),
    banner: page.getByText(/Auto-selected collection/),
  };
}

test("selects the first collection before settings open and allows dismissing the notice", async ({
  page,
}) => {
  await page.route("**/collections-api/", (route) =>
    route.fulfill({ json: collections })
  );
  const { card, select, banner } = await addRagNode(page);
  await expect(card).toContainText("Collection: Guides");
  await card.click();
  await expect(select).toHaveValue("Guides");
  await expect(banner).toContainText("Guides");
  await page.getByRole("button", { name: "Dismiss", exact: true }).click();
  await expect(banner).toBeHidden();
  await expect(select).toHaveValue("Guides");
});

test("keeps a manual choice when reopening settings with paginated collections", async ({
  page,
}) => {
  await page.route("**/collections-api/", (route) =>
    route.fulfill({ json: { results: collections } })
  );
  const { card, select, banner } = await addRagNode(page);
  await card.click();
  await expect(banner).toBeVisible();
  await select.selectOption("Reports");
  await expect(banner).toBeHidden();
  await expect(card).toContainText("Collection: Reports");
  await page.locator(".react-flow__pane").click({ position: { x: 20, y: 20 } });
  await expect(select).toBeHidden();
  await card.click();
  await expect(select).toHaveValue("Reports");
  await expect(banner).toBeHidden();
});

test("shows empty guidance on the card and opens collection setup from settings", async ({
  page,
}) => {
  // mockBackend returns an empty collection list by default.
  const { card, select } = await addRagNode(page);
  await expect(card).toContainText("No collections available");
  await expect(card).not.toContainText("not set");
  await card.click();
  await expect(page.getByText(/No RAG collections found/)).toBeVisible();
  await expect(select).toBeDisabled();
  const popup = page.waitForEvent("popup");
  await page.getByRole("link", { name: "Set up a collection" }).click();
  const setup = await popup;
  await expect(setup).toHaveURL(/\/rag-management$/);
  await expect(
    setup.getByText("Drag and drop or click to upload")
  ).toBeVisible();
});

test("waits for the response before showing collection guidance", async ({
  page,
}) => {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/collections-api/", async (route) => {
    await pending;
    await route.fulfill({ json: collections });
  });
  const { card, select } = await addRagNode(page);
  try {
    await card.click();
    await expect(card).toContainText("Loading collections");
    await expect(select).toBeDisabled();
    await expect(select).toHaveAttribute("aria-busy", "true");
    await expect(page.getByText(/No RAG collections found/)).toBeHidden();
  } finally {
    release();
  }
  await expect(select).toHaveValue("Guides");
  await expect(select).toBeEnabled();
});

test("reports failed requests without suggesting collection setup", async ({
  page,
}) => {
  await page.route("**/collections-api/", (route) =>
    route.fulfill({ status: 500, json: {} })
  );
  const { card, select } = await addRagNode(page);
  await expect(card).toContainText("Unable to load collections");
  await card.click();
  await expect(
    page.getByRole("alert").filter({ hasText: "Unable to load collections" })
  ).toBeVisible();
  await expect(select).toBeDisabled();
  await expect(
    page.getByRole("link", { name: "Set up a collection" })
  ).toBeHidden();
});
