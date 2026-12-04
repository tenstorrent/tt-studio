// SPDX-License-Identifier: Apache-2.0
// SPDX-FileCopyrightText: © 2026 Tenstorrent AI ULC

import { test, expect, type Page } from "@playwright/test";
import { mockBackend, collectPageErrors } from "./helpers";

/**
 * The app layout is mounted (its sidebar brand link is visible) and the page
 * inside it rendered instead of falling back to the page error boundary, which
 * would otherwise hide a crash from these tests.
 */
async function expectPageInLayout(page: Page) {
  await expect(
    page.getByRole("navigation").getByRole("link", { name: "TT-Studio" })
  ).toBeVisible();
  // a page that crashes on its data does so once its first requests are back
  await page.waitForLoadState("networkidle");
  await expect(
    page.getByText("Something went wrong on this page")
  ).toHaveCount(0);
}

test.describe("home page", () => {
  test("renders the app layout and the hardware overview", async ({ page }) => {
    const errors = collectPageErrors(page);
    await mockBackend(page);
    await page.goto("/");

    await expectPageInLayout(page);
    await expect(page.getByText("Hardware", { exact: true }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "Re-scan" })).toBeVisible();
    await expect(
      page.getByText("No Tenstorrent hardware detected")
    ).toBeVisible();

    expect(errors).toEqual([]);
  });
});

// Shallow render checks: every public route must mount inside the app layout
// without a blank page, an uncaught exception, or the page error fallback.
const ROUTES = [
  "/",
  "/models-deployed",
  "/chat",
  "/rag-management",
  "/logs",
  "/object-detection",
  "/face-recognition",
  "/deployed-home",
  "/image-generation",
  "/voice-agent",
  "/speech-to-text",
  "/ocr",
  "/api-info/test-model",
  "/deployment-history",
  "/tts",
  "/video-generation",
  "/apps",
  "/register-model",
  "/embedding",
  "/training",
  "/settings",
  "/coding-agents",
];

test.describe("route smoke tests", () => {
  for (const route of ROUTES) {
    test(`renders ${route}`, async ({ page }) => {
      const errors = collectPageErrors(page);
      await mockBackend(page);
      await page.goto(route);

      await expectPageInLayout(page);
      await expect(page.locator("#root")).not.toBeEmpty();

      expect(
        errors.filter((error) => error.startsWith("Uncaught page error"))
      ).toEqual([]);
    });
  }
});

test.describe("sidebar navigation", () => {
  test("lists every page, dimming demos that no running model can use", async ({
    page,
  }) => {
    await mockBackend(page);
    await page.goto("/");
    await expectPageInLayout(page);

    const nav = page.getByRole("navigation");
    for (const label of [
      "Hardware",
      "Deployments",
      "Deployment History",
      "Knowledge Base",
      "Apps",
      "Chat",
      "Speech to Text",
      "Text to Speech",
      "Voice Agent",
      "Image Generation",
      "Video Generation",
      "Object Detection",
      "Face Recognition",
      "Embedding",
      "Fine-tuning",
      "Settings",
    ]) {
      await expect(nav.getByRole("link", { name: label })).toBeVisible();
    }
    // no deployments in the mocked backend, so a demo page says why it is dim
    await expect(
      nav.getByRole("link", { name: "Image Generation" })
    ).toHaveAttribute("title", /no running model/);
  });

  test("Apps opens the marketplace page", async ({ page }) => {
    await mockBackend(page);
    await page.goto("/");
    await page
      .getByRole("navigation")
      .getByRole("link", { name: "Apps" })
      .click();
    await expect(page).toHaveURL(/\/apps$/);
    await expectPageInLayout(page);
    await expect(page.getByText("Open WebUI").first()).toBeVisible();
  });
});

test.describe("routing edge cases", () => {
  test("unknown paths render the not-found page inside the layout", async ({
    page,
  }) => {
    await mockBackend(page);
    await page.goto("/definitely-not-a-route");

    await expect(
      page.getByText("Page not found", { exact: true })
    ).toBeVisible();
    await expect(page.getByText("/definitely-not-a-route")).toBeVisible();
    await expectPageInLayout(page);

    // and it leads back to the home page
    await page.getByRole("button", { name: "Go to the home page" }).click();
    await expect(page).toHaveURL(/\/$/);
  });

  test("/voice-pipeline redirects to /voice-agent", async ({ page }) => {
    await mockBackend(page);
    await page.goto("/voice-pipeline");

    await expect(page).toHaveURL(/\/voice-agent$/);
  });
});
